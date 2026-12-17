"""Expose the existing recommendation service to the development Harness."""

import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from .career_recommendations import CareerRecommendation, recommend_jobs
from .config import Settings, settings
from .data import source
from .data.mock_store import load
from .errors import AppError
from .identity import CurrentUser, can_access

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


@router.post("/recommendations", response_model=CareerRecommendation)
async def recommendations(body: RecommendationRequest, request: Request) -> CareerRecommendation:
    # The existing service checks the student's scope before reading their profile.
    return await recommend_jobs(body.student_id, counselor(request, body.counselor_id), body.request_id)
