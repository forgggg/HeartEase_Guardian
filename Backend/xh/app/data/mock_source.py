from __future__ import annotations

import json
from pathlib import Path

from .source import AcademicDataSource, AcademicFacts, StudentCandidate, StudentResolution, TermAcademicFacts


class MockAcademicDataSource(AcademicDataSource):
    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    @property
    def source_kind(self) -> str:
        return "mock"

    @property
    def source_trust(self) -> int:
        return 0

    def is_available(self) -> bool:
        return self.path.exists()

    def resolve_student(self, student_ref: str) -> StudentResolution:
        matches = tuple(
            StudentCandidate(
                student_id=str(row["student_id"]),
                class_name=str(row.get("class_name", "")),
            )
            for row in self._load()["students"]
            if row["student_id"] == student_ref or row["name"] == student_ref
        )
        return StudentResolution(candidates=matches)

    def is_authorized(self, counselor_id: str, student_id: str) -> bool:
        return any(
            row["counselor_id"] == counselor_id
            and row["student_id"] == student_id
            and row["active"]
            for row in self._load()["counselor_scopes"]
        )

    def get_facts(self, student_id: str, term: str) -> AcademicFacts | None:
        data = self._load()
        student = next((s for s in data["students"] if s["student_id"] == student_id), None)
        if student is None:
            return None
        term_data = next(
            (t for t in data["terms"] if t["student_id"] == student_id and t["term"] == term),
            None,
        )
        if term_data is None:
            return AcademicFacts(
                student=student,
                term=term,
                current_courses=None,
                previous_courses=None,
                attendance=None,
                credits=None,
                remedial_records=None,
                missing_fields=["term_academic_data"],
                sources=["mock_students"],
                as_of=data["as_of"],
            )
        history = tuple(
            self._term_facts(row, data["as_of"])
            for row in sorted(
                (t for t in data["terms"] if t["student_id"] == student_id),
                key=lambda item: item["term"],
                reverse=True,
            )
        )
        return AcademicFacts(
            student=student,
            term=term,
            current_courses=term_data.get("courses"),
            previous_courses=term_data.get("previous_courses"),
            attendance=term_data.get("attendance"),
            credits=term_data.get("credits"),
            remedial_records=term_data.get("remedial_records"),
            missing_fields=term_data.get("missing_fields", []),
            sources=term_data.get("sources", []),
            as_of=term_data.get("as_of", data["as_of"]),
            history=history,
            source_kind=self.source_kind,
            source_trust=self.source_trust,
        )

    def get_latest_facts(self, student_id: str) -> AcademicFacts | None:
        data = self._load()
        terms = sorted(
            (t["term"] for t in data["terms"] if t["student_id"] == student_id),
            reverse=True,
        )
        if not terms:
            student = next(
                (s for s in data["students"] if s["student_id"] == student_id), None
            )
            return None if student is None else self.get_facts(student_id, "unknown")
        return self.get_facts(student_id, terms[0])

    @staticmethod
    def _term_facts(row: dict, default_as_of: str) -> TermAcademicFacts:
        return TermAcademicFacts(
            term=row["term"],
            courses=row.get("courses"),
            attendance=row.get("attendance"),
            credits=row.get("credits"),
            remedial_records=row.get("remedial_records"),
            as_of=row.get("as_of", default_as_of),
        )
