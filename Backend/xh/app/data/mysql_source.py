from __future__ import annotations

from app.data.source import AcademicDataSource, AcademicFacts, StudentResolution


class MySQLAcademicDataSource(AcademicDataSource):
    """Future seam for the authoritative data platform; intentionally inactive."""

    @property
    def source_kind(self) -> str:
        return "mysql"

    @property
    def source_trust(self) -> int:
        return 2

    def is_available(self) -> bool:
        return False

    def resolve_student(self, student_ref: str) -> StudentResolution:
        raise NotImplementedError("MySQL学业数据源尚未接入")

    def is_authorized(self, counselor_id: str, student_id: str) -> bool:
        raise NotImplementedError("MySQL权限数据尚未接入")

    def get_facts(self, student_id: str, term: str) -> AcademicFacts | None:
        raise NotImplementedError("MySQL学业数据源尚未接入")

    def get_latest_facts(self, student_id: str) -> AcademicFacts | None:
        raise NotImplementedError("MySQL学业数据源尚未接入")
