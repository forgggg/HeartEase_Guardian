"""Dispatch authorized student tasks over internal service contracts."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from typing import Literal

import httpx
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from ..campus_queries import SingleProfileView
from ..common.identity import Principal
from ..fenghuo.screening import Report, Roster, purpose_for, screen
from ..fenghuo.signals import Purpose, Snapshot
from ..intent.contracts import describe_task
from ..intent.models import IntentTask
from ..intent.registry import REGISTRY
from ..intent.screening import ScreenFocus
from .career import CareerRecommendation
from .memory import MemoryManager

logger = logging.getLogger(__name__)
ServiceName = Literal["academic", "career"]


class StudentProfile(BaseModel):
    source_kind: Literal["mock", "mysql"] = "mock"
    student_id: str
    major: str
    class_name: str


class ProgramProgress(BaseModel):
    plan: str
    earned: int = Field(ge=0)
    minimum: int = Field(gt=0)
    thesis: str
    review: str


class CounselorProfile(StudentProfile):
    school: str = ""
    enrollment: dict[str, str] = Field(default_factory=dict)
    progress: ProgramProgress | None = None
    campus: dict[str, str] = Field(default_factory=dict)
    recognition: dict[str, str] = Field(default_factory=dict)
    job_search: dict[str, str] = Field(default_factory=dict)
    college: str = ""
    degree: str = ""
    enroll_year: str = ""
    grad_year: str = ""
    profile_as_of: str | None = None
    cities: list[str] = Field(default_factory=list)
    roles: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    certificates: list[str] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    internships: list[str] = Field(default_factory=list)
    awards: list[str] = Field(default_factory=list)


class RosterEntry(BaseModel, extra="forbid"):
    student_id: str
    student_number: str | None = Field(default=None, pattern=r"^[0-9]{10}$")
    name: str
    class_name: str
    major: str | None = None
    college: str | None = None


ROSTER_ROWS = TypeAdapter(list[RosterEntry])


class DisplayContact(BaseModel):
    student_id: str
    student_number: str | None = Field(default=None, pattern=r"^[0-9]{10}$")
    name: str
    class_name: str
    phone: str | None = None
    email: str | None = None
    support: dict[str, str] | None = None


class CourseResult(BaseModel):
    course_name: str
    score: float | None
    credits: float | None
    passed: bool | None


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
    rank: str | None = None
    cet4: int | None = None
    cet6: int | None = None
    late_count: int | None = None
    leave_count: int | None = None
    previous_average_score: float | None = None
    courses: list[CourseResult] = Field(default_factory=list)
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
    data: AcademicOverview | CareerRecommendation | StudentProfile | Snapshot | None = None
    class_name: str = ""


@dataclass(frozen=True)
class TaskExecution:
    task_id: str
    service: ServiceName
    branches: tuple[StudentBranch, ...] = ()
    resolution: Literal["resolved", "no_evidence", "unavailable", "ambiguous"] = "resolved"


class ServiceUnavailable(Exception):
    pass


def student_id_from_ref(ref: str | None) -> str | None:
    if not ref:
        return None
    namespace, _, student_id = ref.partition(":")
    return student_id if namespace in {"student", "xh", "pc"} and student_id else None


@dataclass(frozen=True)
class ExecutionPlan:
    """A checked, ordered subset of the input plan. An edge never makes a task runnable on its own."""
    runnable: tuple[IntentTask, ...]
    waiting: frozenset[str]


def prepare_execution(tasks: list[IntentTask], principal: Principal | None) -> ExecutionPlan:
    """Validate all bindings and permissions before any branch can issue an I/O request."""
    seen = {}
    waiting = set()
    runnable = []
    for task in tasks:
        spec = REGISTRY.get(task.intent)
        if not spec or spec.target != task.target or task.id in seen:
            raise PermissionError
        name = task.known_fields.get("student_name")
        if task.subject_ref:
            sid = student_id_from_ref(task.subject_ref) or task.subject_ref
            if name or (principal and not principal.allows_student(sid)):
                raise PermissionError
        if task.query:
            try:
                read = spec.resolve(task.query)
                if describe_task(task) != task.query:
                    raise PermissionError
            except ValueError as exc:
                raise PermissionError from exc
            if principal and read.permission and not principal.permits(read.permission):
                raise PermissionError
        if principal and (
            task.profile_view in {"phone", "email", "contacts"} and not principal.permits("contact.read")
            or task.screen_focus and not principal.permits("risk.screen")
        ):
            raise PermissionError
        if (task.roster_scope or task.profile_view == "roster" or task.screen_focus) and (
            len(tasks) != 1 or name or task.subject_ref or task.depends_on
        ):
            raise PermissionError
        if task.depends_on:
            parent = seen.get(task.depends_on[0])
            if (len(task.depends_on) != 1 or not parent or parent.intent != "policy_lookup"
                    or task.intent != "academic_risk" or parent.subject_ref != task.subject_ref
                    or parent.known_fields.get("student_name") != name):
                raise PermissionError
        seen[task.id] = task
        if task.missing_fields or waiting.intersection(task.depends_on):
            waiting.add(task.id)
        else:
            runnable.append(task)
    return ExecutionPlan(tuple(runnable), frozenset(waiting))


async def execute_bound(
    service: "StudentService", task: IntentTask, owner_id: str, request_id: str,
) -> TaskExecution:
    """A timeout only affects this read. A changed binding invalidates the whole authorization."""
    if task.subject_ref and (not student_id_from_ref(task.subject_ref) or task.known_fields.get("student_name")):
        raise PermissionError
    try:
        result = await service.execute(task, owner_id, request_id)
    except (TimeoutError, httpx.HTTPError, ServiceUnavailable, ValidationError):
        return TaskExecution(task.id, service.name, resolution="unavailable")
    if result.task_id != task.id:
        raise PermissionError
    if task.subject_ref and any(
        student_id_from_ref(branch.subject_ref) != student_id_from_ref(task.subject_ref)
        for branch in result.branches
    ):
        raise PermissionError
    return result


def fenghuo_purpose(task: IntentTask) -> Purpose | None:
    fields = task.known_fields
    if (task.intent, task.target) == ("warning_lookup", "fenghuo"):
        return "history"
    if (task.intent, task.target) == ("academic_risk", "fenghuo"):
        focus = fields.get("risk_type")
        if focus == "combined":
            return "combined"
        return "program" if focus in {"graduation_delay", "required_gap", "retake_schedule"} else "risk"
    if (task.intent == "policy_lookup" and "student_identity" in task.data_requirements
            and fields.get("policy_topic") in {"毕业要求", "毕业条件", "培养方案"}):
        return "program"
    if task.intent == "academic_review" and fields.get("academic_focus") == "graduation_gap":
        return "program"
    return None


class StudentService:
    managed_directory = False
    live_directory = False
    name: ServiceName
    namespace: str
    operation: str
    response_model: type[AcademicOverview] | type[CareerRecommendation]

    def __init__(
        self, client: httpx.AsyncClient, counselor_map: dict[str, str], timeout: float, concurrency: int,
        *, authority: Callable[[str], Principal] | None = None,
    ) -> None:
        self.authority = authority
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

    async def check_availability(self) -> str:
        """Exercise the configured service, credential and data adapter without selecting a student."""
        from uuid import uuid4

        if not self.counselor_map:
            return "not_configured"
        try:
            async with asyncio.timeout(self.timeout):
                for counselor in set(self.counselor_map.values()):
                    response = await self._post("visibility", counselor, uuid4().hex, student_ids=[])
                    if response.status_code in (401, 403):
                        return "unauthorized"
                    if response.status_code != 200:
                        return "unavailable"
                    if response.json() not in ({"student_ids": []}, {"student_ids": [], "class_names": {}}):
                        return "invalid_response"
        except (ServiceUnavailable, TimeoutError):
            return "unavailable"
        except ValueError:
            return "invalid_response"
        return "ok"

    async def visible_refs(self, owner_id: str, refs: set[str], request_id: str, *, history=False) -> set[str]:
        counselor = self.counselor_map.get(owner_id)
        requested = sorted(ref.removeprefix(self.namespace) for ref in refs if ref.startswith(self.namespace))
        principal = self.authority(owner_id) if self.authority else None
        if principal:
            requested = [sid for sid in requested if principal.allows_student(sid)]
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
        return visible & {self.namespace + sid for sid in requested}

    async def execute(self, task: IntentTask, owner_id: str, request_id: str) -> TaskExecution:
        counselor = self.counselor_map.get(owner_id)
        student_name = task.known_fields.get("student_name")
        known_id = student_id_from_ref(task.subject_ref) if not student_name else None
        student_ref = student_name or known_id
        principal = self.authority(owner_id) if self.authority else None
        if principal and known_id and not principal.allows_student(known_id):
            return TaskExecution(task.id, self.name, resolution="no_evidence")
        if not counselor or not student_ref:
            return TaskExecution(task.id, self.name, resolution="no_evidence")
        try:
            response = await self._post("resolve", counselor, request_id, student_ref=student_ref)
            if self.managed_directory and response.status_code == 409:
                return TaskExecution(task.id, self.name, resolution="ambiguous")
            if response.status_code == 403:
                return TaskExecution(task.id, self.name, resolution="no_evidence")
            response.raise_for_status()
            result = ResolvedStudents.model_validate_json(response.content)
        except (ServiceUnavailable, httpx.HTTPError, ValidationError):
            return TaskExecution(task.id, self.name, resolution="unavailable")

        ids = dict.fromkeys(sid for sid in result.student_ids
                            if (not known_id or sid == known_id) and (not principal or principal.allows_student(sid)))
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
            profile_only = task.intent == "student_lookup"
            if profile_only and self.name == "career" and (
                task.profile_view in {"phone", "email", "contacts", "student_id"}
                or self.live_directory
            ):
                # Only resolve here. Read the selected contact field under fresh authorization at display time.
                return StudentBranch(ref, "answered", class_name=class_name)
            purpose = fenghuo_purpose(task) if self.name == "academic" else None
            operation, schema = self.operation, self.response_model
            args = self.arguments(task)
            if profile_only:
                operation, args = "profile", {}
                schema = CounselorProfile if self.name == "career" else StudentProfile
            elif purpose:
                operation, schema = "fenghuo", Snapshot
                args = {"purpose": purpose, "period": "previous" if args["period"] == "previous" else "current"}
            response = await self._post(operation, counselor, request_id, student_id=student_id, **args)
            if response.status_code in {403, 404}:
                return StudentBranch(ref, "no_evidence")
            response.raise_for_status()
            data = schema.model_validate_json(response.content)
            if isinstance(data, Snapshot) and data.purpose != purpose:
                return StudentBranch(ref, "unavailable")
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

    async def screen(self, owner_id: str, request_id: str, focus: ScreenFocus) -> Report:
        counselor = self.counselor_map.get(owner_id)
        if not counselor:
            raise PermissionError
        try:
            principal = self.authority(owner_id) if self.authority else None
            if principal and not principal.permits("risk.screen"):
                raise PermissionError
            fields = {}
            if principal and principal.student_scope is not None:
                fields["student_ids"] = sorted(sid for sid in principal.student_scope if not sid.startswith("preview-"))
            response = await self._post("fenghuo/screen", counselor, request_id, purpose=purpose_for(focus), **fields)
            response.raise_for_status()
            roster = Roster.model_validate_json(response.content)
            if principal and any(not principal.allows_student(row.student_id) for row in roster.rows):
                raise PermissionError
            return await asyncio.to_thread(screen, roster, focus)
        except (httpx.HTTPError, ValueError) as exc:
            raise ServiceUnavailable from exc

    def arguments(self, task: IntentTask) -> dict[str, str]:
        period = {"本学期": "current", "上学期": "previous"}.get(task.known_fields.get("time_range"), "latest")
        return {"period": period}


class CareerService(StudentService):
    name = "career"
    namespace = "pc:"
    operation = "recommendations"
    response_model = CareerRecommendation

    async def check_contact_scope(self, owner_id: str, refs: list[str], request_id: str):
        for start in range(0, len(refs), 100):
            ids = [ref.removeprefix("pc:") for ref in refs[start:start + 100]]
            response = await self._post("contact_visibility", self.counselor_map[owner_id], request_id, student_ids=ids)
            if response.status_code == 403:
                raise PermissionError
            try:
                response.raise_for_status()
                allowed = ResolvedStudents.model_validate_json(response.content)
            except (httpx.HTTPError, ValidationError) as exc:
                raise ServiceUnavailable from exc
            if set(allowed.student_ids) != set(ids):
                raise PermissionError

    async def number_ref(self, owner_id: str, number: str, request_id: str) -> str | None:
        if not self.managed_directory or not self.authority:
            raise PermissionError
        grant = self.authority(owner_id)
        try:
            response = await self._post("resolve", self.counselor_map[owner_id], request_id, student_ref=number)
            response.raise_for_status()
            ids = ResolvedStudents.model_validate_json(response.content).student_ids
        except (httpx.HTTPError, ValidationError, KeyError):
            raise ServiceUnavailable from None
        return "student:" + ids[0] if len(ids) == 1 and grant.allows_student(ids[0]) else None

    async def roster_refs(self, owner_id: str, request_id: str) -> list[str]:
        """Use explicit account assignments only. The directory can narrow, never expand, this set."""
        principal = self.authority(owner_id) if self.authority else None
        if not principal or principal.role != "counselor" or principal.student_scope is None:
            raise PermissionError
        refs = {self.namespace + sid for sid in principal.student_scope if not sid.startswith("preview-")}
        return sorted(await self.visible_refs(owner_id, refs, request_id))

    async def read_fields(self, owner_id: str, ref: str, request_id: str, view: str) -> dict[str, str]:
        """Read only a selected class or major after output review."""
        sid = student_id_from_ref(ref)
        if (not self.live_directory or not self.authority or not sid or not ref.startswith(self.namespace)
                or not self.authority(owner_id).allows_student(sid) or owner_id not in self.counselor_map):
            raise PermissionError
        response = await self._post("profile", self.counselor_map[owner_id], request_id, student_id=sid, view=view)
        if response.status_code == 403:
            raise PermissionError
        try:
            response.raise_for_status()
            row = response.json()
            expected = {"class_name", "major"} if view == "class_major" else {view}
            if (not isinstance(row, dict) or row.pop("student_id", None) != sid or set(row) != expected
                    or not all(isinstance(value, str) for value in row.values())):
                raise ServiceUnavailable
            return row
        except (ValueError, httpx.HTTPError) as exc:
            raise ServiceUnavailable from exc

    async def roster(self, owner_id: str, refs: list[str], request_id: str, *,
                     include_number=False, include_profile=False, names_only=False) -> list[RosterEntry]:
        """Resolve names only for final delivery. Reject changed, incomplete or overbroad batches."""
        principal = self.authority(owner_id) if self.authority else None
        counselor = self.counselor_map.get(owner_id)
        ids = [ref.removeprefix(self.namespace) for ref in refs]
        if (not counselor or not principal or principal.student_scope is None
                or any(not principal.allows_student(sid) for sid in ids)):
            raise PermissionError
        rows = []
        for start in range(0, len(ids), 100):
            batch = ids[start:start + 100]
            options = {"include_number": True} if self.managed_directory and include_number else {}
            if names_only and self.live_directory:
                options["names_only"] = True
            if include_profile:
                if not self.live_directory or len(ids) != 1:
                    raise PermissionError
                options["include_profile"] = True
            response = await self._post("roster", counselor, request_id, student_ids=batch, **options)
            if response.status_code == 403:
                raise PermissionError
            try:
                response.raise_for_status()
                entries = ROSTER_ROWS.validate_json(response.content)
            except (httpx.HTTPError, ValidationError) as exc:
                raise ServiceUnavailable from exc
            by_id = {entry.student_id: entry for entry in entries}
            if len(by_id) != len(entries) or set(by_id) != set(batch):
                raise PermissionError
            rows.extend(by_id[sid] for sid in batch)
        return rows

    async def contact(self, owner_id: str, ref: str, view: SingleProfileView | Literal["support"], request_id: str) -> DisplayContact:
        counselor = self.counselor_map.get(owner_id)
        student_id = student_id_from_ref(ref)
        if self.authority:
            principal = self.authority(owner_id)
            if not student_id or not principal.allows_student(student_id):
                raise PermissionError
            if view in {"support", "profile"} and not principal.permits("profile.support"):
                raise PermissionError
            if view != "support" and not principal.permits("contact.read"):
                raise PermissionError
        if not counselor or not student_id or not ref.startswith("pc:"):
            raise PermissionError
        try:
            response = await self._post(
                "contacts", counselor, request_id, student_id=student_id,
                field=view,
            )
            if response.status_code in {403, 404}:
                raise PermissionError
            response.raise_for_status()
            data = DisplayContact.model_validate_json(response.content)
            if data.student_id != student_id:
                raise PermissionError
            return data
        except (httpx.HTTPError, ValidationError) as exc:
            raise ServiceUnavailable from exc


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
    allow_demo = True

    def __init__(self, academic: AcademicService | None, career: CareerService | None,
                 record_reader: RecordReader | None = None, record_timeout: float = 3) -> None:
        self.memory = MemoryManager()
        self.record_reader = record_reader
        self.academic = academic
        self.career = career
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

    async def bound_roster(self, owner: str, request_id: str, previous: set[str] | None) -> list[str]:
        if not self.career:
            raise ServiceUnavailable
        if previous is None:
            return await self.career.roster_refs(owner, request_id)
        if not previous:
            raise PermissionError
        refs = {"pc:" + sid for sid in previous}
        if refs != await self.career.visible_refs(owner, refs.copy(), request_id):
            raise PermissionError
        return sorted(refs)

    async def execute(self, task: IntentTask, owner_id: str, request_id: str) -> TaskExecution:
        service = self.services[task.intent, task.target]
        return await execute_bound(service, task, owner_id, request_id)

    async def visible_refs(self, owner_id: str, refs: set[str], request_id: str, *, history=False) -> set[str]:
        results = await asyncio.gather(*(
            service.visible_refs(owner_id, refs, request_id, history=history) for service in dict.fromkeys(self.services.values())
        ))
        return set().union(*results)
