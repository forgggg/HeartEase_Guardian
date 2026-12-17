"""Academics accessed by the authenticated development Harness."""

import hmac
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from app.agents.profile import RuleBasedProfileAgent
from app.config import Settings, settings
from app.data.dependencies import academic_source
from app.data.source import AcademicFacts
from app.errors import AppError

bearer = HTTPBearer(auto_error=False)
Identifier = Annotated[str, Field(min_length=1, max_length=100)]


def require_harness(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    current: Annotated[Settings, Depends(settings)],
) -> None:
    token = current.academic_harness_token.get_secret_value()
    if current.app_env != "dev" or not token:
        raise AppError(404, "NOT_FOUND", "接口不可用")
    if credentials is None or not hmac.compare_digest(credentials.credentials.encode(), token.encode()):
        raise AppError(401, "UNAUTHORIZED_CALLER", "服务身份校验失败")


router = APIRouter(
    prefix="/internal/v1/academic", include_in_schema=False, dependencies=[Depends(require_harness)],
)


class AccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    counselor_id: Identifier
    request_id: Identifier


class ResolveRequest(AccessRequest):
    student_ref: Identifier


class VisibilityRequest(AccessRequest):
    student_ids: list[Identifier] = Field(max_length=100)


class ResolvedStudents(BaseModel):
    student_ids: list[str]


class ProfileRequest(AccessRequest):
    student_id: Identifier


class StudentProfile(BaseModel):
    student_id: str
    major: str
    class_name: str


class OverviewRequest(ProfileRequest):
    period: Literal["current", "previous", "latest"] = "latest"


class Overview(BaseModel):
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
    absence_count: int | None
    failed_courses: list[str] | None
    missing_fields: list[str]


def has_term_data(facts: AcademicFacts | None) -> bool:
    return facts is not None and any(value is not None for value in (
        facts.current_courses, facts.credits, facts.attendance,
    ))


@router.post("/resolve", response_model=ResolvedStudents)
def resolve(body: ResolveRequest, current: Annotated[Settings, Depends(settings)]) -> ResolvedStudents:
    source = academic_source(current)
    if not source.is_available():
        raise AppError(503, "ACADEMIC_SOURCE_UNAVAILABLE", "学海数据源暂不可用")
    matches = source.resolve_student(body.student_ref).candidates
    return ResolvedStudents(student_ids=list(dict.fromkeys(
        candidate.student_id for candidate in matches if source.is_authorized(body.counselor_id, candidate.student_id)
    )))


@router.post("/visibility", response_model=ResolvedStudents)
def visibility(body: VisibilityRequest, current: Annotated[Settings, Depends(settings)]) -> ResolvedStudents:
    source = academic_source(current)
    if not source.is_available():
        raise AppError(503, "ACADEMIC_SOURCE_UNAVAILABLE", "学海数据源暂不可用")
    return ResolvedStudents(student_ids=[
        student_id for student_id in dict.fromkeys(body.student_ids)
        if source.is_authorized(body.counselor_id, student_id)
        and any(candidate.student_id == student_id for candidate in source.resolve_student(student_id).candidates)
    ])


@router.post("/profile", response_model=StudentProfile)
def profile(body: ProfileRequest, current: Annotated[Settings, Depends(settings)]) -> StudentProfile:
    source = academic_source(current)
    if not source.is_available():
        raise AppError(503, "ACADEMIC_SOURCE_UNAVAILABLE", "学海数据源暂不可用")
    if not source.is_authorized(body.counselor_id, body.student_id):
        raise AppError(404, "NO_VISIBLE_STUDENT", "当前可查范围内未找到匹配学生")
    facts = source.get_latest_facts(body.student_id)
    if not facts or facts.student.get("student_id") != body.student_id:
        raise AppError(404, "NO_VISIBLE_STUDENT", "当前可查范围内未找到匹配学生")
    return StudentProfile(student_id=body.student_id, major=facts.student.get("major") or "",
                          class_name=facts.student.get("class_name") or "")


@router.post("/overview", response_model=Overview)
def overview(body: OverviewRequest, current: Annotated[Settings, Depends(settings)]) -> Overview:
    source = academic_source(current)
    if not source.is_available():
        raise AppError(503, "ACADEMIC_SOURCE_UNAVAILABLE", "学海数据源暂不可用")
    if not source.is_authorized(body.counselor_id, body.student_id):
        raise AppError(404, "NO_VISIBLE_STUDENT", "当前可查范围内未找到匹配学生")

    term = {"latest": None, "current": current.academic_current_term, "previous": current.academic_previous_term}[body.period]
    requested = source.get_facts(body.student_id, term) if term else None
    has_requested = has_term_data(requested)
    period_matches = body.period == "latest" or has_requested
    facts = requested if has_requested else source.get_latest_facts(body.student_id)
    if facts is None:
        raise AppError(404, "NO_VISIBLE_STUDENT", "当前可查范围内未找到匹配学生")
    if not has_term_data(facts) and not facts.academic_summary:
        raise AppError(404, "NO_ACADEMIC_DATA", "学生暂无可核验的学业数据")

    profile = RuleBasedProfileAgent(current.profile_decay_factor, current.profile_max_history_terms).build_profile(facts)
    unknown_courses = not facts.current_courses or any(course.passed is None for course in profile.course_facts)
    failed_courses = [course.course_name for course in profile.course_facts if course.passed is False]
    missing_fields = list(profile.missing_fields)
    if unknown_courses:
        missing_fields.append("course_pass_status")
    return Overview(
        student_id=profile.student.student_id, name=profile.student.name, class_name=profile.student.class_name,
        term=profile.term, requested_term=term, period_matches=period_matches,
        source_kind=profile.source_kind, data_as_of=profile.data_as_of,
        average_score=profile.indicators.average_score, gpa=profile.indicators.gpa,
        earned_credits=profile.indicators.earned_credits, expected_credits=profile.indicators.expected_credits,
        absence_count=profile.indicators.absence_count,
        failed_courses=None if unknown_courses and not failed_courses else failed_courses,
        missing_fields=missing_fields,
    )
