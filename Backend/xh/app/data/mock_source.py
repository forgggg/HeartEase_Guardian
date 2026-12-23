from __future__ import annotations

import json
from pathlib import Path

from .source import AcademicDataSource, AcademicFacts, StudentCandidate, StudentResolution, TermAcademicFacts
from .terms import normalize_term, term_key


class MockAcademicDataSource(AcademicDataSource):
    def __init__(self, path: Path, *, snapshot: bool = False) -> None:
        self.path = path
        self._snapshot = snapshot
        self._data: dict | None = None

    def _load(self) -> dict:
        if self._data is not None:
            return self._data
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if self._snapshot:
            self._data = data
        return data

    @property
    def source_kind(self) -> str:
        return "mock"

    @property
    def source_trust(self) -> int:
        return 0

    def is_available(self) -> bool:
        return self.path.exists()

    def student_ids(self) -> list[str]:
        return [str(row["student_id"]) for row in self._load()["students"]]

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
            and row["active"] is True
            for row in self._load()["counselor_scopes"]
        )

    def get_facts(self, student_id: str, term: str) -> AcademicFacts | None:
        return self._facts(student_id, term)

    def get_latest_facts(self, student_id: str) -> AcademicFacts | None:
        return self._facts(student_id, None)

    def _facts(self, student_id: str, term: str | None) -> AcademicFacts | None:
        data = self._load()
        student = next((s for s in data["students"] if s["student_id"] == student_id), None)
        if student is None:
            return None
        rows = sorted(
            (row for row in data["terms"] if row["student_id"] == student_id),
            key=lambda row: term_key(row["term"]),
            reverse=True,
        )
        if term is None:
            term_data = rows[0] if rows else None
        else:
            term_data = next((row for row in rows if row["term"] == term), None)
            if term_data is None:
                requested = normalize_term(term)
                aliases = [row for row in rows if normalize_term(row["term"]) == requested]
                term_data = aliases[0] if len(aliases) == 1 else None
        if term_data is None:
            return AcademicFacts(
                student=student,
                term=term or "unknown",
                current_courses=None,
                previous_courses=None,
                attendance=None,
                credits=None,
                remedial_records=None,
                missing_fields=["term_academic_data"],
                sources=["mock_students"],
                as_of=data["as_of"],
            )
        history = tuple(self._term_facts(row, data["as_of"]) for row in rows)
        return AcademicFacts(
            student=student,
            term=term_data["term"],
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
