"""Actor-bound read-only academic projections. No global search or alternate source."""

from __future__ import annotations

from uuid import uuid4

from .source import (
    AcademicDataSource,
    AcademicFacts,
    StudentCandidate,
    StudentResolution,
)


class MySQLAcademicDataSource(AcademicDataSource):
    source_kind = "mysql"
    source_trust = 2

    def __init__(self, directory, counselor_id: str, request_id: str | None = None):
        self.directory = directory
        self.actor = counselor_id
        self.request_id = request_id or uuid4().hex

    def _read(self, operation, **params):
        return self.directory.read(self.actor, "academic", operation, self.request_id, **params)

    def is_available(self) -> bool:
        try:
            status, _ = self._read("visibility", student_ids=[])
            return status == 200
        except RuntimeError:
            return False

    def resolve_student(self, student_ref: str) -> StudentResolution:
        status, rows = self._read("resolve", student_ref=student_ref)
        if status == 409:
            raise ValueError("请用学号核对同名学生")
        if status != 200:
            raise PermissionError
        return StudentResolution(
            tuple(
                StudentCandidate(sid, rows["class_names"][sid])
                for sid in rows["student_ids"]
                if self.is_authorized(self.actor, sid)
            )
        )

    def is_authorized(self, counselor_id: str, student_id: str) -> bool:
        if counselor_id != self.actor:
            return False
        status, rows = self._read("visibility", student_ids=[student_id])
        return status == 200 and rows["student_ids"] == [student_id]

    def overview(self, student_id: str, period: str, term: str | None = None):
        return self._read("overview", student_id=student_id, period=period, term=term)

    def _facts(self, student_id, term):
        status, row = self.overview(student_id, "exact" if term else "latest", term)
        if status == 404:
            return None
        if status != 200:
            raise PermissionError
        summary = {k: row[k] for k in ("average_score", "gpa", "rank", "cet4", "cet6", "earned_credits")}
        return AcademicFacts(
            student={k: row[k] for k in ("student_id", "name", "class_name")},
            term=row["term"],
            as_of=row["data_as_of"],
            source_kind="mysql",
            source_trust=self.source_trust,
            current_courses=None,
            previous_courses=None,
            attendance=None,
            credits=None,
            remedial_records=None,
            missing_fields=sorted(
                set(row["missing_fields"]) | {"courses", "attendance", "credits", "remedial_records"}
            ),
            sources=["academic_term_fact"],
            academic_summary=summary,
        )

    def get_facts(self, student_id: str, term: str) -> AcademicFacts | None:
        if not term or not term.strip():
            raise ValueError("需要指明学期")
        return self._facts(student_id, term)

    def get_latest_facts(self, student_id: str) -> AcademicFacts | None:
        return self._facts(student_id, None)
