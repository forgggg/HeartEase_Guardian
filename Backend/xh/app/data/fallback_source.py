from __future__ import annotations

from app.authorization import StudentAuthorization
from app.data.source import AcademicDataSource, AcademicFacts, StudentResolution


class FallbackAcademicDataSource(AcademicDataSource):
    """Select one complete source for the whole request; never mixes table rows."""

    def __init__(
        self,
        primary: AcademicDataSource,
        fallback: AcademicDataSource,
        authorization_source: StudentAuthorization | None = None,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.authorization_source = authorization_source or fallback

    @property
    def active(self) -> AcademicDataSource:
        return self.primary if self.primary.is_available() else self.fallback

    @property
    def source_kind(self) -> str:
        return self.active.source_kind

    @property
    def source_trust(self) -> int:
        return self.active.source_trust

    def is_available(self) -> bool:
        return self.active.is_available()

    def resolve_student(self, student_ref: str) -> StudentResolution:
        return self.active.resolve_student(student_ref)

    def is_authorized(self, counselor_id: str, student_id: str) -> bool:
        return self.authorization_source.is_authorized(counselor_id, student_id)

    def get_facts(self, student_id: str, term: str) -> AcademicFacts | None:
        return self.active.get_facts(student_id, term)

    def get_latest_facts(self, student_id: str) -> AcademicFacts | None:
        return self.active.get_latest_facts(student_id)
