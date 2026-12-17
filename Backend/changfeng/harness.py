"""Dispatch authorized student tasks over internal service contracts."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from ..intent.models import IntentTask
from .career import CareerRecommendation

logger = logging.getLogger(__name__)
ServiceName = Literal["academic", "career"]


class StudentProfile(BaseModel):
    student_id: str
    major: str
    class_name: str


class AcademicOverview(BaseModel):
    student_id: str
    name: str
    class_name: str
    term: str
    requested_term: str | None
    period_matches: bool
    source_kind: Literal["mock", "excel", "mysql"]
    data_as_of: str
    average_score: float | None
    gpa: float | None
    earned_credits: float | None
    expected_credits: float | None
    absence_count: int | None = Field(ge=0, strict=True)
    failed_courses: list[str] | None
    missing_fields: list[str]


class ResolvedStudents(BaseModel):
    student_ids: list[str]
    class_names: dict[str, str] = Field(default_factory=dict)


BranchStatus = Literal["answered", "no_evidence", "unavailable"]


@dataclass(frozen=True)
class StudentBranch:
    subject_ref: str
    status: BranchStatus
    data: AcademicOverview | CareerRecommendation | StudentProfile | None = None
    class_name: str = ""


@dataclass(frozen=True)
class TaskExecution:
    task_id: str
    service: ServiceName
    branches: tuple[StudentBranch, ...] = ()
    resolution: Literal["resolved", "no_evidence", "unavailable"] = "resolved"


class ServiceUnavailable(Exception):
    pass


def student_id_from_ref(ref: str | None) -> str | None:
    if not ref:
        return None
    namespace, _, student_id = ref.partition(":")
    return student_id if namespace in {"student", "xh", "pc"} and student_id else None


class StudentService:
    name: ServiceName
    namespace: str
    operation: str
    response_model: type[AcademicOverview] | type[CareerRecommendation]

    def __init__(
        self, client: httpx.AsyncClient, counselor_map: dict[str, str], timeout: float, concurrency: int,
    ) -> None:
        self.client = client
        self.counselor_map = counselor_map
        self.timeout = timeout
        self.capacity = asyncio.Semaphore(concurrency)

    async def _post(self, operation: str, counselor: str, request_id: str, *, history=False, **fields) -> httpx.Response:
        start = monotonic()
        outcome = "unavailable"
        try:
            async with asyncio.timeout(self.timeout):
                async with self.capacity:
                    response = await self.client.post(
                        f"internal/v1/{self.name}/{operation}",
                        headers={"X-Request-Id": request_id, "X-Access-Purpose": "history" if history else "task"},
                        json={"counselor_id": counselor, "request_id": request_id, **fields},
                    )
            outcome = str(response.status_code)
            return response
        except (httpx.HTTPError, TimeoutError) as exc:
            outcome = type(exc).__name__
            raise ServiceUnavailable from exc
        finally:
            logger.info(
                "Student tool request_id=%s service=%s operation=%s status=%s duration_ms=%d",
                request_id, self.name, operation, outcome, round((monotonic() - start) * 1000),
            )

    async def visible_refs(self, owner_id: str, refs: set[str], request_id: str, *, history=False) -> set[str]:
        counselor = self.counselor_map.get(owner_id)
        requested = sorted(ref.removeprefix(self.namespace) for ref in refs if ref.startswith(self.namespace))
        if not requested:
            return set()
        if not counselor:
            raise ServiceUnavailable
        visible: set[str] = set()
        for start in range(0, len(requested), 100):
            try:
                response = await self._post(
                    "visibility", counselor, request_id, history=history, student_ids=requested[start:start + 100],
                )
                response.raise_for_status()
                result = ResolvedStudents.model_validate_json(response.content)
                visible.update(self.namespace + student_id for student_id in result.student_ids)
            except (httpx.HTTPError, ValidationError) as exc:
                raise ServiceUnavailable from exc
        return visible & refs

    async def execute(self, task: IntentTask, owner_id: str, request_id: str) -> TaskExecution:
        counselor = self.counselor_map.get(owner_id)
        student_name = task.known_fields.get("student_name")
        known_id = student_id_from_ref(task.subject_ref) if not student_name else None
        student_ref = student_name or known_id
        if not counselor or not student_ref:
            return TaskExecution(task.id, self.name, resolution="no_evidence")
        try:
            response = await self._post("resolve", counselor, request_id, student_ref=student_ref)
            if response.status_code == 403:
                return TaskExecution(task.id, self.name, resolution="no_evidence")
            response.raise_for_status()
            result = ResolvedStudents.model_validate_json(response.content)
        except (ServiceUnavailable, httpx.HTTPError, ValidationError):
            return TaskExecution(task.id, self.name, resolution="unavailable")

        ids = dict.fromkeys(student_id for student_id in result.student_ids if not known_id or student_id == known_id)
        if not ids:
            return TaskExecution(task.id, self.name, resolution="no_evidence")
        branches = await asyncio.gather(*(
            self._read(task, counselor, request_id, student_id, result.class_names.get(student_id, ""))
            for student_id in ids
        ))
        return TaskExecution(task.id, self.name, tuple(branches))

    def arguments(self, task: IntentTask) -> dict[str, str]:
        return {}

    async def _read(
        self, task: IntentTask, counselor: str, request_id: str, student_id: str, class_name: str,
    ) -> StudentBranch:
        ref = self.namespace + student_id
        try:
            profile_only = task.intent == "student_lookup" and self.name == "academic"
            response = await self._post(
                "profile" if profile_only else self.operation, counselor, request_id, student_id=student_id,
                **({} if profile_only else self.arguments(task)),
            )
            if response.status_code in {403, 404}:
                return StudentBranch(ref, "no_evidence")
            response.raise_for_status()
            schema = StudentProfile if profile_only else self.response_model
            data = schema.model_validate_json(response.content)
            result_id = data.profile.student_id if isinstance(data, CareerRecommendation) else data.student_id
            if result_id == student_id:
                return StudentBranch(ref, "answered", data, class_name)
        except (ServiceUnavailable, httpx.HTTPError, ValidationError):
            pass
        return StudentBranch(ref, "unavailable")


class AcademicService(StudentService):
    name = "academic"
    namespace = "xh:"
    operation = "overview"
    response_model = AcademicOverview

    def arguments(self, task: IntentTask) -> dict[str, str]:
        period = {"本学期": "current", "上学期": "previous"}.get(task.known_fields.get("time_range"), "latest")
        return {"period": period}


class CareerService(StudentService):
    name = "career"
    namespace = "pc:"
    operation = "recommendations"
    response_model = CareerRecommendation


RECORD_TARGETS = {"warning_lookup": "fenghuo", "todo_lookup": "data_engine"}


@dataclass(frozen=True)
class RecordBatch:
    """A scoped result from a trusted provider. None means it could not query the source."""
    owner_id: str
    task_id: str
    text: str
    subject_refs: tuple[str, ...] = ()


RecordReader = Callable[[IntentTask, str, str], Awaitable[RecordBatch | None]]


class Harness:
    def __init__(self, academic: AcademicService | None, career: CareerService | None,
                 record_reader: RecordReader | None = None, record_timeout: float = 3) -> None:
        self.record_reader = record_reader
        self.record_timeout = record_timeout
        self.services: dict[tuple[str, str], StudentService] = {}
        if academic:
            self.services["academic_review", "xuehai"] = academic
            # Development adapter while the data engine is not deployed. Same identity and visibility checks.
            self.services["student_lookup", "data_engine"] = academic
        if career:
            self.services["career_advice", "pengcheng"] = career

    async def read_records(self, task: IntentTask, owner_id: str, request_id: str) -> RecordBatch | None:
        if self.record_reader is None or RECORD_TARGETS.get(task.intent) != task.target:
            return None
        try:
            async with asyncio.timeout(self.record_timeout):
                batch = await self.record_reader(task, owner_id, request_id)
        except (TimeoutError, httpx.HTTPError, ServiceUnavailable, ValidationError):
            return None
        if batch is None:
            return None
        if (not isinstance(batch, RecordBatch) or batch.owner_id != owner_id or batch.task_id != task.id
                or not isinstance(batch.text, str) or not batch.text.strip()
                or not isinstance(batch.subject_refs, tuple)):
            raise PermissionError
        # The provider resolves the subject under the caller's ACL. Recheck each student's
        # scope at publication and on replay via the existing academic visibility adapter.
        if task.intent == "warning_lookup" and not batch.subject_refs:
            raise PermissionError
        if any(not isinstance(ref, str) or not ref.startswith("xh:") or not student_id_from_ref(ref) for ref in batch.subject_refs):
            raise PermissionError
        if task.subject_ref and any(student_id_from_ref(ref) != student_id_from_ref(task.subject_ref)
                                    for ref in batch.subject_refs):
            raise PermissionError
        return batch

    def supports(self, task: IntentTask) -> bool:
        return (task.intent, task.target) in self.services

    async def execute(self, task: IntentTask, owner_id: str, request_id: str) -> TaskExecution:
        service = self.services[task.intent, task.target]
        try:
            return await service.execute(task, owner_id, request_id)
        except (TimeoutError, httpx.HTTPError, ServiceUnavailable, ValidationError):
            # Isolate expected dependency failures, never turn an authorization error into success.
            return TaskExecution(task.id, service.name, resolution="unavailable")

    async def visible_refs(self, owner_id: str, refs: set[str], request_id: str, *, history=False) -> set[str]:
        results = await asyncio.gather(*(
            service.visible_refs(owner_id, refs, request_id, history=history) for service in dict.fromkeys(self.services.values())
        ))
        return set().union(*results)
