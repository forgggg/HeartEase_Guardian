from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class StudentCandidate:
    student_id: str
    class_name: str


@dataclass(frozen=True)
class StudentResolution:
    candidates: tuple[StudentCandidate, ...]


@dataclass(frozen=True)
class TermAcademicFacts:
    term: str
    courses: list[dict[str, Any]] | None
    attendance: list[dict[str, Any]] | None
    credits: dict[str, Any] | None
    remedial_records: list[dict[str, Any]] | None
    as_of: str


@dataclass(frozen=True)
class AcademicFacts:
    student: dict[str, Any]
    term: str
    current_courses: list[dict[str, Any]] | None
    previous_courses: list[dict[str, Any]] | None
    attendance: list[dict[str, Any]] | None
    credits: dict[str, Any] | None
    remedial_records: list[dict[str, Any]] | None
    missing_fields: list[str]
    sources: list[str]
    as_of: str
    history: tuple[TermAcademicFacts, ...] = ()
    source_kind: str = "mock"
    source_trust: int = 0
    academic_summary: dict[str, Any] | None = None


class AcademicDataSource(ABC):
    @property
    @abstractmethod
    def source_kind(self) -> str: ...

    @property
    @abstractmethod
    def source_trust(self) -> int: ...

    @abstractmethod
    def is_available(self) -> bool: ...

    @abstractmethod
    def resolve_student(self, student_ref: str) -> StudentResolution: ...

    @abstractmethod
    def is_authorized(self, counselor_id: str, student_id: str) -> bool: ...

    @abstractmethod
    def get_facts(self, student_id: str, term: str) -> AcademicFacts | None: ...

    @abstractmethod
    def get_latest_facts(self, student_id: str) -> AcademicFacts | None: ...
