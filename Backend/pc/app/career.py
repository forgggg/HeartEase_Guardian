from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, TypeAdapter

from . import audit
from .config import settings
from .data import source
from .data.mock_store import load as load_mock
from .errors import AppError, error_responses
from .identity import CurrentUser, can_access, get_current_user
from .models import StudentMatchProfile, StudentPreferences
from .recruitment.models import JobMatch, RecruitmentSource
from .recruitment.service import find_matches
from .student_profiles import get_matching_profile

router = APIRouter(prefix="/career", tags=["就业咨询"])
AlumniFactor = Literal["major", "skills", "projects", "internships", "certificates", "gpa"]
JobFactor = Literal["major", "gpa", "skills", "certificates", "experience", "city", "alumni"]
ALUMNI_FACTORS = {"major", "skills", "projects", "internships", "certificates", "gpa"}
JOB_FACTORS = {"major", "gpa", "skills", "certificates", "experience", "city", "alumni"}


class AlumniBackground(BaseModel):
    as_of: date
    gpa: float | None
    skill_ids: list[str] | None
    certificate_ids: list[str] | None
    project_tags: list[str] | None
    internship_tags: list[str] | None


class AlumniOutcome(BaseModel):
    type: Literal["employment", "internship", "further_study"]
    role_id: str | None
    job_title: str | None
    organization: str
    city_id: str
    observed_on: date
    study_field: str | None = None


class AlumniCase(BaseModel):
    case_id: str
    graduation_year: int
    major_id: str
    profile_at_application: AlumniBackground
    outcome: AlumniOutcome
    source: RecruitmentSource


class AlumniRules(BaseModel):
    weights: dict[AlumniFactor, int]
    min_known_applicable_weight: int
    minimum_similarity: float
    top_cases_per_role: int


class JobRules(BaseModel):
    scale: int
    weights: dict[JobFactor, int]
    rank_when_unknown_weight_at_most: int
    critical_soft_fields: list[JobFactor]
    score_precision: int


class CareerRules(BaseModel):
    version: int
    alumni_matching: AlumniRules
    job_scoring: JobRules


class CaseMatch(BaseModel):
    case_id: str
    graduation_year: int
    similarity: float = Field(description="0–100，演示画像相似度")
    shared_skill_ids: list[str]
    shared_project_tags: list[str]
    shared_internship_tags: list[str]
    outcome: AlumniOutcome
    source: RecruitmentSource


class CareerDirection(BaseModel):
    role_id: str
    name: str
    cases: list[CaseMatch]
    eligible_job_count: int


class ScorePart(BaseModel):
    points: float | None
    weight: int
    status: Literal["scored", "unknown", "not_applicable"]


class RecommendedJob(BaseModel):
    match: JobMatch
    score: float | None = Field(description="演示匹配度，信息不足时为空")
    breakdown: dict[JobFactor, ScorePart]
    evidence_case_ids: list[str]
    skill_gaps: list[str] | None
    certificate_gaps: list[str] | None


class ConsultRequest(BaseModel):
    question: str = Field(min_length=1, max_length=240, examples=["张晨想在西安做 Java 后端，有什么建议？"])


class Consultation(BaseModel):
    student_id: str
    student_name: str
    as_of: date
    dataset_version: str
    rule_version: int
    role_ids: list[str]
    city_ids: list[str]
    company_count: int
    job_count: int
    pending_job_count: int
    directions: list[CareerDirection]
    study_cases: list[CaseMatch]
    jobs: list[RecommendedJob]
    pending_jobs: list[JobMatch]


@lru_cache
def _career_data(root: Path) -> tuple[list[AlumniCase], CareerRules]:
    try:
        cases = TypeAdapter(list[AlumniCase]).validate_json((root / "alumni_cases.json").read_bytes())
        rules = CareerRules.model_validate_json((root / "matching_rules.json").read_bytes())
        if len({item.case_id for item in cases}) != len(cases):
            raise ValueError("往届案例 ID 重复")
        if any(item.source.kind != "synthetic" for item in cases):
            raise ValueError("演示案例必须标注 synthetic")
        for weights, keys in (
            (rules.alumni_matching.weights, ALUMNI_FACTORS), (rules.job_scoring.weights, JOB_FACTORS),
        ):
            if set(weights) != keys or any(weight <= 0 for weight in weights.values()):
                raise ValueError("评分规则缺少权重或含无效权重")
        return cases, rules
    except (OSError, ValueError) as exc:
        raise AppError(503, "CAREER_DATA_UNAVAILABLE", "演示案例或匹配规则无法读取") from exc


def _shared(left: list[str] | None, right: list[str] | None) -> list[str]:
    return sorted(set(left or []) & set(right or []))


def _similarity(left: list[str] | None, right: list[str] | None) -> Fraction | None:
    if left is None or right is None:
        return None
    union = set(left) | set(right)
    return Fraction(len(_shared(left, right)), len(union)) if union else None


def _case_similarity(student: StudentMatchProfile, case: AlumniCase, rules: AlumniRules) -> Fraction | None:
    prior = case.profile_at_application
    gpa = None
    if student.gpa is not None and prior.gpa is not None:
        gpa = max(Fraction(0), 1 - abs(Fraction(str(student.gpa)) - Fraction(str(prior.gpa))))
    ratios = {
        "major": Fraction(student.major_id == case.major_id) if student.major_id else None,
        "skills": _similarity(student.skill_ids, prior.skill_ids),
        "projects": _similarity(student.project_tags, prior.project_tags),
        "internships": _similarity(student.internship_tags, prior.internship_tags),
        "certificates": _similarity(student.certificate_ids, prior.certificate_ids),
        "gpa": gpa,
    }
    applicable = {key: ratio for key, ratio in ratios.items() if ratio is not None}
    base = sum(rules.weights[key] for key in applicable)
    if not base or base < rules.min_known_applicable_weight:
        return None
    return sum((rules.weights[key] * ratio for key, ratio in applicable.items()), Fraction(0)) / base


def _alumni_matches(student: StudentMatchProfile, cases: list[AlumniCase], rules: AlumniRules,
                    as_of: date, roles: list[str]):
    by_role = defaultdict(list)
    studies = []
    if student.graduation_year is None:
        return by_role, studies
    ranked = []
    for case in cases:
        if case.graduation_year >= student.graduation_year:
            continue
        if not case.profile_at_application.as_of <= case.outcome.observed_on <= as_of:
            continue
        if roles and case.outcome.role_id not in roles and case.outcome.type != "further_study":
            continue
        score = _case_similarity(student, case, rules)
        if score is not None and score >= Fraction(str(rules.minimum_similarity)):
            ranked.append((score, case))
    ranked.sort(key=lambda item: (-item[0], -item[1].graduation_year, item[1].case_id))
    for score, case in ranked:
        if case.outcome.type == "further_study":
            group = studies
        elif case.outcome.role_id:
            group = by_role[case.outcome.role_id]
        else:
            continue
        if len(group) >= rules.top_cases_per_role:
            continue
        prior = case.profile_at_application
        group.append((score, CaseMatch(
            case_id=case.case_id, graduation_year=case.graduation_year,
            similarity=round(float(score * 100), 2),
            shared_skill_ids=_shared(student.skill_ids, prior.skill_ids),
            shared_project_tags=_shared(student.project_tags, prior.project_tags),
            shared_internship_tags=_shared(student.internship_tags, prior.internship_tags),
            outcome=case.outcome, source=case.source,
        )))
    return by_role, studies


def _coverage(target: list[str], actual: list[str] | None) -> tuple[bool, Fraction | None]:
    return bool(target), Fraction(len(_shared(target, actual)), len(target)) if target and actual is not None else None


def _score_job(student: StudentMatchProfile, match: JobMatch, evidence: list, rules: JobRules):
    req, pref = match.job.requirements, match.job.preferences
    target = pref.preferred_gpa if pref.preferred_gpa is not None else req.minimum_gpa
    gpa = Fraction(str(student.gpa)) if student.gpa is not None else None
    projects, internships = student.project_tags, student.internship_tags
    tags = [*(projects or []), *(internships or [])]
    experience = _coverage(pref.preferred_experience_tags, tags)
    if pref.preferred_experience_tags and (projects is None or internships is None) and experience[1] != 1:
        experience = (True, None)
    cities = student.preferences.city_ids if student.preferences else None
    ratios = {
        "major": (bool(req.major_ids), Fraction(1)),
        "gpa": (target is not None, Fraction(gpa >= Fraction(target)) if target is not None and gpa is not None else None),
        "skills": _coverage(pref.preferred_skill_ids or req.required_skill_ids, student.skill_ids),
        "certificates": _coverage(pref.preferred_certificate_ids or req.required_certificate_ids, student.certificate_ids),
        "experience": experience,
        "city": (cities != [], Fraction(match.job.city_id in cities) if cities is not None else None),
        "alumni": (True, evidence[0][0] if evidence else Fraction(0)),
    }
    parts = {}
    points, weight, missing = Fraction(0), 0, set()
    for key, (applies, ratio) in ratios.items():
        part_weight = rules.weights[key]
        if not applies:
            parts[key] = ScorePart(points=None, weight=0, status="not_applicable")
            continue
        weight += part_weight
        if ratio is None:
            missing.add(key)
        part_points = (ratio or Fraction(0)) * part_weight
        points += part_points
        parts[key] = ScorePart(points=round(float(part_points), rules.score_precision),
                               weight=part_weight, status="unknown" if ratio is None else "scored")
    rankable = not (missing & set(rules.critical_soft_fields)) and (
        sum(rules.weights[key] for key in missing) <= rules.rank_when_unknown_weight_at_most
    )
    score = points * rules.scale / weight if rankable else None
    skills = student.skill_ids
    certs = student.certificate_ids
    item = RecommendedJob(
        match=match, score=round(float(score), rules.score_precision) if score is not None else None,
        breakdown=parts, evidence_case_ids=[case.case_id for _, case in evidence],
        skill_gaps=sorted(set(pref.preferred_skill_ids) - set(skills)) if skills is not None else None,
        certificate_gaps=sorted(set(pref.preferred_certificate_ids) - set(certs)) if certs is not None else None,
    )
    return (score is None, -(score or 0), -(ratios["skills"][1] or 0), match.job.job_id), item


def _student_id(question: str, user: CurrentUser) -> str:
    ids = set(re.findall(r"(?<!\d)\d{8,32}(?!\d)", question))
    if len(ids) == 1:
        return next(iter(ids))
    if len(ids) > 1:
        raise AppError(422, "STUDENT_AMBIGUOUS", "请一次查询一名学生")
    candidates = [
        student for student in source.all_students()
        if student.name and student.name in question and can_access(user, student.id)
    ]
    if not candidates:
        raise AppError(404, "STUDENT_NOT_FOUND", "未找到可以查询的学生", "请在问题中填写学生姓名或学号")
    if len(candidates) > 1:
        raise AppError(422, "STUDENT_AMBIGUOUS", "找到多名学生，请填写学号",
                       "、".join(f"{item.name} {item.id}" for item in candidates))
    return candidates[0].id


def _mentions(question: str, catalog: dict) -> list[str]:
    def normalize(value):
        return "".join(value.casefold().split())
    prompt = normalize(question)
    return [
        key for key, item in catalog.items()
        if any(normalize(label) in prompt for label in (key, item.name, *item.aliases) if label)
    ]


@router.post(
    "/consult", response_model=Consultation,
    summary="演示 4.1 历届案例、4.2 招聘匹配与 4.3 综合推荐",
    responses=error_responses(401, 403, 404, 503),
)
def consult(req: ConsultRequest, user: Annotated[CurrentUser, Depends(get_current_user)]) -> Consultation:
    config = settings()
    snapshot = load_mock().fixed_profiles
    if (config.app_env, config.data_mode, config.recruitment_backend) != ("dev", "mock", "mock") or snapshot is None:
        raise AppError(503, "CAREER_DEMO_UNAVAILABLE", "就业咨询演示需要开发环境的 Mock 数据")
    if re.search(r"不要|不考虑|不想去|排除", req.question):
        raise AppError(422, "QUERY_UNSUPPORTED", "请直接写出想查询的岗位方向和城市")
    sid = _student_id(req.question, user)
    student = get_matching_profile(sid, user)
    demo_student = load_mock().students.get(sid)
    if demo_student is None or not student.dataset_version:
        raise AppError(404, "DEMO_STUDENT_NOT_FOUND", "这名学生暂无完整的演示画像")
    roles = _mentions(req.question, snapshot.taxonomy.roles)
    cities = _mentions(req.question.replace("西安理工大学", ""), snapshot.taxonomy.cities)
    if cities:
        preferences = student.preferences or StudentPreferences()
        student = student.model_copy(update={
            "preferences": preferences.model_copy(update={"city_ids": cities, "city_restriction": True}),
        })

    eligible = find_matches(student, roles, "eligible", 100, 0)
    jobs = list(eligible.items)
    for offset in range(100, eligible.total, 100):
        jobs.extend(find_matches(student, roles, "eligible", 100, offset).items)
    pending = []
    for offset in range(0, eligible.pending_job_count, 100):
        pending.extend(find_matches(student, roles, "needs_confirmation", 100, offset).items)
    cases, rules = _career_data(config.mock_dir)
    history, studies = _alumni_matches(student, cases, rules.alumni_matching, eligible.as_of, roles)
    job_counts = defaultdict(int)
    recommendations = []
    for match in jobs:
        role = match.job.role_id
        job_counts[role] += 1
        recommendations.append(_score_job(student, match, history.get(role, []), rules.job_scoring))
    recommendations.sort(key=lambda item: item[0])
    directions = [
        CareerDirection(role_id=role, name=snapshot.taxonomy.roles[role].name,
                        cases=[case for _, case in items], eligible_job_count=job_counts[role])
        for role, items in sorted(history.items(), key=lambda pair: (-pair[1][0][0], pair[0]))
        if role in snapshot.taxonomy.roles
    ]
    audit.record(user.id, "career.consult", "student", sid,
                 {"jobs": eligible.job_count, "directions": len(directions)})
    return Consultation(
        student_id=sid, student_name=demo_student.name, as_of=eligible.as_of,
        dataset_version=student.dataset_version, rule_version=rules.version, role_ids=roles, city_ids=cities,
        company_count=eligible.company_count, job_count=eligible.job_count, pending_job_count=eligible.pending_job_count,
        directions=directions, study_cases=[case for _, case in studies],
        jobs=[job for _, job in recommendations], pending_jobs=pending,
    )
