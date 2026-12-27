"""Academics accessed by the authenticated development Harness."""

import hmac
import re
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from app.agents.profile import RuleBasedProfileAgent
from app.api.fenghuo_access import AuditedRoute, begin
from app.config import Settings, settings
from app.data.dependencies import academic_source
from app.data.source import AcademicFacts
from app.domain.academic.indicators import attendance_total, calculate_indicators
from app.domain.academic.indicators import require_quality, quality_issues
from app.domain.fenghuo import RuleSet, evaluate_rules, recent_terms, term_alias
from app.domain.fenghuo_policy import VERSION
from app.errors import AppError
from app.integrations.fenghuo import LocalFenghuoAdapter
from app.schemas.responses import WarningResult
from app.storage.warning_store import WarningStore

bearer = HTTPBearer(auto_error=False)
Identifier = Annotated[str, Field(min_length=1, max_length=100)]


def require_harness(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    current: Annotated[Settings, Depends(settings)],
) -> None:
    event = begin(request, current) if request.scope["route"].name in {"screen", "fenghuo"} else None
    token = current.academic_harness_token.get_secret_value()
    if current.app_env != "dev" or not token:
        raise AppError(404, "NOT_FOUND", "接口不可用")
    if (credentials is None or len(request.headers.getlist("authorization")) != 1
            or not hmac.compare_digest(credentials.credentials.encode(), token.encode())
            or any(hmac.compare_digest(secret.get_secret_value().encode(), token.encode())
                   for secret in current.fenghuo_access_tokens.values())):
        raise AppError(401, "UNAUTHORIZED_CALLER", "服务身份校验失败")
    if event:
        event.actor, event.role = "academic_harness", "service"


router = APIRouter(
    route_class=AuditedRoute, prefix="/internal/v1/academic", include_in_schema=False, dependencies=[Depends(require_harness)],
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


class RiskRequest(ProfileRequest):
    purpose: Literal["history", "risk", "program", "combined"]
    period: Literal["current", "previous"] = "current"


class ScreenRequest(AccessRequest):
    student_ids: list[Identifier] | None = Field(default=None, max_length=500)
    purpose: Literal["risk", "combined", "program"]


def _signal(result: WarningResult) -> dict:
    # Never relay document contents, free-form notes, caller IDs or internal record IDs.
    return {
        "version": result.ruleset_version, "level": result.warning_level,
        "conditions": [
            {"field": item.rule.field, "operator": item.rule.operator, "threshold": item.rule.threshold,
             "status": item.status, "actual_value": item.actual_value,
             **({"is_lower_bound": True} if item.is_lower_bound else {}),
             "rule_id": item.rule.rule_id, "rule_level": item.rule.warning_level,
             "locator": item.rule.source_locator if item.rule.rule_id.startswith("FH_DOC_")
             or item.rule.version == VERSION else None}
            for item in result.rule_decisions
        ],
    }


def _trace(request: Request, body: RiskRequest | ScreenRequest):
    event = request.state.audit
    event.action += "." + body.purpose
    if re.fullmatch(r"(?:teacher_[0-9]{3}|T[0-9]{3})", body.counselor_id):
        event.actor = body.counselor_id
    if re.fullmatch(r"[0-9a-f]{32}", body.request_id):
        event.target = body.request_id  # Correlation only. One chat turn may perform several reads.


@router.post("/fenghuo/screen")
def screen(body: ScreenRequest, request: Request, current: Annotated[Settings, Depends(settings)]) -> dict:
    """One authorized roster and one rule version per run. Never switch to a fallback roster."""
    _trace(request, body)
    source = academic_source(current, snapshot=True)
    primary = source.primary
    if not primary.is_available():
        raise AppError(503, "ACADEMIC_SOURCE_UNAVAILABLE", "筛查数据源不可用")
    term = current.academic_current_term
    if body.purpose != "program" and not term:
        raise AppError(503, "TERM_UNAVAILABLE", "未设置当前学期")
    try:
        selected = set(body.student_ids) if body.student_ids is not None else None
        ids = [sid for sid in primary.student_ids()
               if (selected is None or sid in selected) and source.is_authorized(body.counselor_id, sid)]
        if len(ids) != len(set(ids)) or len(ids) > 500:
            raise ValueError("学生范围重复或超过联调上限")
        rules = LocalFenghuoAdapter(current).active_rules() if body.purpose != "program" else None
        request.state.audit.version = rules.version if rules else None
        rows = []
        for sid in sorted(ids):
            try:
                facts = (primary.get_latest_facts(sid) if body.purpose == "program"
                         else primary.get_facts(sid, term))
                if not facts or str(facts.student.get("student_id")) != sid:
                    raise ValueError("学生资料不匹配")
                data = _projection(facts, body.purpose, term, rules)
                rows.append(dict(student_id=sid, name=facts.student.get("name") or "", data=data))
            except (KeyError, TypeError, ValueError, ArithmeticError):
                rows.append(dict(student_id=sid, data=None))
        return dict(purpose=body.purpose, rows=rows)
    except (sqlite3.Error, OSError, KeyError, TypeError, ValueError) as exc:
        raise AppError(503, "FENGHUO_UNAVAILABLE", "批量筛查暂不可用") from exc


@router.post("/fenghuo")
def fenghuo(body: RiskRequest, request: Request, current: Annotated[Settings, Depends(settings)]) -> dict:
    _trace(request, body)
    source = academic_source(current)
    if not source.is_available():
        raise AppError(503, "ACADEMIC_SOURCE_UNAVAILABLE", "学海数据源暂不可用")
    if not source.is_authorized(body.counselor_id, body.student_id):
        raise AppError(404, "NO_VISIBLE_STUDENT", "当前可查范围内未找到匹配学生")

    term = current.academic_current_term if body.period == "current" else current.academic_previous_term
    if body.purpose == "program" or not term:
        facts = source.get_latest_facts(body.student_id)
    else:
        facts = source.get_facts(body.student_id, term)
    if not facts or facts.student.get("student_id") != body.student_id:
        raise AppError(404, "NO_VISIBLE_STUDENT", "当前可查范围内未找到匹配学生")
    try:
        rules = LocalFenghuoAdapter(current).active_rules() if body.purpose in {"risk", "combined"} else None
        request.state.audit.version = rules.version if rules else None
        result = _projection(facts, body.purpose, term, rules)
        if body.purpose == "history" and result.get("term"):
            limit = 10
            rows = WarningStore(current.var_dir).triggered(body.student_id, facts.term, limit + 1)
            return dict(result, more=len(rows) > limit, records=[
                {"created_at": row.created_at, "review": row.review.outcome if row.review else None,
                 "signal": _signal(row.warning)} for row in rows[:limit]
            ])
        return result
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise AppError(503, "FENGHUO_UNAVAILABLE", "烽火查询暂不可用") from exc


def _projection(facts: AcademicFacts, purpose: str, term: str | None, rules: RuleSet | None) -> dict:
    result = dict(student_id=str(facts.student["student_id"]), class_name=facts.student.get("class_name") or "",
                  source_kind=facts.source_kind, purpose=purpose)
    if purpose == "program":
        return dict(result, major=facts.student.get("major") or "", grade=str(facts.student.get("grade") or ""))
    if purpose == "combined":
        result.update(major=facts.student.get("major") or "", grade=str(facts.student.get("grade") or ""))
    if not term or facts.term not in {term, term_alias(term)}:
        return result  # Never substitute the latest grade report for an unspecified school calendar.
    result["term"] = facts.term
    if rules and has_term_data(facts):
        if set(quality_issues(facts)) - {"ambiguous_term", "duplicate_course", "invalid_passed"}:
            return result
        history = recent_terms(facts)
        metrics = calculate_indicators(facts).model_dump()
        if facts.current_courses and not history:
            # Unresolved repeat attempts cannot count as distinct failures in the rule engine either.
            metrics.update(average_score=None, failed_course_count=None, failed_course_lower_bound=None,
                           core_failed_course_count=None)
        # A "previous" row in the source can be older than the adjacent academic term.
        previous = history[1]["average"] if len(history) > 1 else None
        metrics["previous_average_score"] = previous
        metrics["average_score_change"] = (
            round(history[0]["average"] - previous, 2)
            if previous is not None and history[0]["average"] is not None else None
        )
        warning = evaluate_rules(rules, facts=metrics, term=facts.term)
        return dict(result, as_of=facts.as_of, signal=_signal(warning), terms=history)
    return result


class CourseResult(BaseModel):
    course_name: str
    score: float | None
    credits: float | None
    passed: bool | None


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
    rank: str | None
    cet4: int | None
    cet6: int | None
    late_count: int | None
    leave_count: int | None
    previous_average_score: float | None
    courses: list[CourseResult]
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
    source = academic_source(current, snapshot=True)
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

    require_quality(facts, body.student_id, facts.term)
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
        rank=profile.indicators.rank, previous_average_score=profile.indicators.previous_average_score,
        cet4=profile.indicators.cet4_score or None, cet6=profile.indicators.cet6_score or None,
        late_count=profile.indicators.late_count,
        leave_count=attendance_total(facts.attendance, "leave_count"),
        courses=[CourseResult.model_validate(course, from_attributes=True) for course in profile.course_facts],
        earned_credits=profile.indicators.earned_credits, expected_credits=profile.indicators.expected_credits,
        absence_count=profile.indicators.absence_count,
        failed_courses=None if unknown_courses and not failed_courses else failed_courses,
        missing_fields=missing_fields,
    )
