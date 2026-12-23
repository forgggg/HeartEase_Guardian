"""Expose the existing recommendation service to the development Harness."""

import hmac
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from .career_recommendations import CareerRecommendation, recommend_jobs
from .config import Settings, settings
from .data import source
from .data.mock_store import load
from .errors import AppError
from .identity import CurrentUser, can_access
from .models import StudentExperience
from .student_profiles import get_profile

bearer = HTTPBearer(auto_error=False)
Identifier = Annotated[str, Field(min_length=1, max_length=100)]
StudentId = Annotated[str, Field(min_length=1, max_length=32)]


def require_harness(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    current: Annotated[Settings, Depends(settings)],
) -> None:
    token = current.career_harness_token.get_secret_value()
    if current.app_env != "dev" or not token:
        raise AppError(404, "NOT_FOUND", "接口不可用")
    if credentials is None or not hmac.compare_digest(credentials.credentials.encode(), token.encode()):
        raise AppError(401, "UNAUTHORIZED_CALLER", "服务身份校验失败")
    if (current.data_mode, current.identity_mode, current.recruitment_backend) != ("mock", "mock", "mock"):
        raise AppError(503, "CAREER_MVP_UNAVAILABLE", "鹏程联调需要 Mock 数据和身份")


router = APIRouter(
    prefix="/internal/v1/career", include_in_schema=False, dependencies=[Depends(require_harness)],
)


class AccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    counselor_id: Identifier
    request_id: Identifier


class ResolveRequest(AccessRequest):
    student_ref: Identifier


class VisibilityRequest(AccessRequest):
    student_ids: list[StudentId] = Field(max_length=100)


class RecommendationRequest(AccessRequest):
    student_id: StudentId


class ContactRequest(RecommendationRequest):
    field: Literal["phone", "email", "contacts", "profile", "support"]


class RosterEntry(BaseModel):
    student_id: str
    name: str
    class_name: str


class DisplayContact(RosterEntry):
    phone: str | None = None
    email: str | None = None
    support: dict[str, str] | None = None


class ResolvedStudents(BaseModel):
    student_ids: list[str]
    class_names: dict[str, str] = Field(default_factory=dict)


def counselor(request: Request, counselor_id: str) -> CurrentUser:
    actor = load().identity.users.get(counselor_id)
    if actor is None or actor.role != "counselor":
        raise AppError(403, "COUNSELOR_REQUIRED", "需要有效的辅导员身份")
    request.state.actor = actor.id
    return CurrentUser(id=actor.id, name=actor.name, role=actor.role, scope=actor.student_scope)


@router.post("/resolve", response_model=ResolvedStudents)
def resolve(body: ResolveRequest, request: Request) -> ResolvedStudents:
    actor = counselor(request, body.counselor_id)
    matches = {
        student.id: student.class_name for student in source.all_students()
        if (student.name == body.student_ref or student.id == body.student_ref) and can_access(actor, student.id)
    }
    return ResolvedStudents(student_ids=list(matches), class_names=matches)


@router.post("/visibility", response_model=ResolvedStudents)
def visibility(body: VisibilityRequest, request: Request) -> ResolvedStudents:
    actor = counselor(request, body.counselor_id)
    candidates = set(body.student_ids)
    return ResolvedStudents(student_ids=[
        student.id for student in source.all_students() if student.id in candidates and can_access(actor, student.id)
    ])


@router.post("/roster", response_model=list[RosterEntry])
def roster(body: VisibilityRequest, request: Request, response: Response) -> list[RosterEntry]:
    """Only the requested, currently visible identities. Never fetch contact or profile details."""
    actor = counselor(request, body.counselor_id)
    candidates = set(body.student_ids)
    response.headers["Cache-Control"] = "private, no-store"
    return [
        RosterEntry(student_id=student.id, name=student.name, class_name=student.class_name)
        for student in source.all_students() if student.id in candidates and can_access(actor, student.id)
    ]


def experience_detail(item: StudentExperience) -> str:
    period = " 至 ".join(v for v in (item.start, item.end) if v)
    header = " · ".join(v for v in (item.title, item.org, period) if v)
    return "　".join([header, *(b.text for b in item.bullets if b.text)])


@router.post("/profile")
def profile(body: RecommendationRequest, request: Request) -> dict:
    """Return only profile facts. Direct identifiers and contact fields stay out of the answer pipeline."""
    student = get_profile(body.student_id, counselor(request, body.counselor_id))
    result = student.model_dump(include={
        "class_name", "college", "major", "degree", "enroll_year", "grad_year", "skills",
        "awards", "certificates", "profile_as_of",
    })
    result.update(student_id=student.id, projects=[p.title for p in student.projects],
                  internships=[i.title for i in student.internships])
    if extra := load().counselor_profiles.get(student.id):
        result.update(
            school=student.school, enrollment=extra.enrollment, campus=extra.campus,
            recognition=extra.recognition, job_search=extra.job_search,
            progress=extra.progress.model_dump(), projects=[experience_detail(p) for p in student.projects],
            internships=[experience_detail(i) for i in student.internships],
        )
    if (preferences := student.preferences) and (fixed := load().fixed_profiles):
        taxonomy = fixed.taxonomy
        result["roles"] = [taxonomy.roles[k].name for k in preferences.role_ids or [] if k in taxonomy.roles]
        result["cities"] = [taxonomy.cities[k].name for k in preferences.city_ids or [] if k in taxonomy.cities]
    return result


@router.post("/contacts", response_model=DisplayContact, response_model_exclude_none=True)
def contacts(body: ContactRequest, request: Request, response: Response) -> DisplayContact:
    student = get_profile(body.student_id, counselor(request, body.counselor_id))
    response.headers["Cache-Control"] = "private, no-store"
    support = None
    if body.field in {"profile", "support"} and (extra := load().counselor_profiles.get(student.id)):
        support = {
            "资料日期": extra.as_of.isoformat(), "性别": student.gender, "生源地": student.hometown,
            **extra.support,
        }
    return DisplayContact(
        student_id=student.id, name=student.name, class_name=student.class_name,
        phone=student.phone if body.field in {"phone", "contacts", "profile"} else None,
        email=student.email if body.field in {"email", "contacts", "profile"} else None,
        support=support,
    )


@router.post("/recommendations", response_model=CareerRecommendation)
async def recommendations(body: RecommendationRequest, request: Request) -> CareerRecommendation:
    # The existing service checks the student's scope before reading their profile.
    return await recommend_jobs(body.student_id, counselor(request, body.counselor_id), body.request_id)
