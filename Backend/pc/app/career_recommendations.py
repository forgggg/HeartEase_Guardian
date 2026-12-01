from __future__ import annotations

from asyncio import gather
from collections import defaultdict
from datetime import date
from fractions import Fraction
from hashlib import sha256
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import audit
from .alumni.data import AlumniDataError
from .alumni.matching import similar_students
from .alumni.models import Destination, MatchDimension
from .career import CareerRules, RecommendedJob, load_career_rules, score_job
from .config import settings
from .data.mock_schema import CareerTaxonomy
from .data.mock_store import load as load_mock
from .errors import AppError, error_responses
from .identity import CurrentUser, get_current_user
from .logging_setup import REQUEST_ID
from .models import StudentExperience, StudentMatchProfile, StudentProfile
from .recruitment.models import JobMatch
from .recruitment.service import collect_matches
from .student_profiles import get_profile, to_match_profile

router = APIRouter(prefix="/v1/career", tags=["就业咨询"])

# 只关联含义明确的岗位名称，其他去向仍可作为往届案例展示。
ROLE_BY_POSITION = {
    "Java 后端开发工程师": "backend_java",
    "金融科技（Java 开发）": "backend_java",
    "前端开发工程师": "frontend_web",
    "测试工程师": "qa_automation",
    "测试开发工程师": "qa_automation",
    "测试开发实习生": "qa_automation",
    "网络运维工程师": "ops_cloud",
    "信息运维岗": "ops_cloud",
}


class RecommendationRequest(BaseModel):
    student_id: str = Field(min_length=1, max_length=32, examples=["202210700001"])


class ProfileEvidence(StudentMatchProfile):
    profile_id: str = "profile"
    status: Literal["ok"] = "ok"
    name: str
    major: str
    degree: str
    skills: list[str]
    certificates: list[str]
    projects: list[StudentExperience]
    internships: list[StudentExperience]


class AlumniEvidence(BaseModel):
    case_id: str
    graduation_year: int
    major: str
    similarity: int
    dimensions: list[MatchDimension]
    destinations: list[Destination]


class DirectionEvidence(BaseModel):
    role_id: str
    label: str
    case_count: int
    case_ids: list[str]


class AlumniResults(BaseModel):
    status: Literal["ok", "unavailable"] = "ok"
    direction_counts: list[DirectionEvidence] = Field(default_factory=list)
    cases: dict[str, AlumniEvidence] = Field(default_factory=dict)
    study_case_ids: list[str] = Field(default_factory=list)
    other_case_ids: list[str] = Field(default_factory=list)


class RecruitmentResults(BaseModel):
    status: Literal["ok", "unavailable"] = "ok"
    eligible_company_count: int | None = None
    eligible_job_count: int | None = None
    pending_job_count: int | None = None
    ineligible_job_count: int | None = None
    ranked_jobs: list[RecommendedJob] = Field(default_factory=list)
    unranked_jobs: list[JobMatch] = Field(default_factory=list)
    pending_jobs: list[JobMatch] = Field(default_factory=list)


class SourceRef(BaseModel):
    type: Literal["profile", "case", "job"]
    id: str


class AdviceItem(BaseModel):
    title: str
    text: str
    source_refs: list[SourceRef]


class AdviceResults(BaseModel):
    status: Literal["rule_based"] = "rule_based"
    items: list[AdviceItem]


class CareerRecommendation(BaseModel):
    request_id: str
    status: Literal["complete", "partial"]
    as_of: date
    data_source: Literal["mock"] = "mock"
    dataset_version: str
    rule_version: int
    profile: ProfileEvidence
    alumni: AlumniResults
    recruitment: RecruitmentResults
    advice: AdviceResults


def _match_alumni(
    profile: StudentProfile, student: StudentMatchProfile, taxonomy: CareerTaxonomy,
    as_of: date, rules: CareerRules,
) -> AlumniResults:
    city_ids = student.preferences.city_ids if student.preferences else None
    cities = [taxonomy.cities[key].name for key in city_ids or [] if key in taxonomy.cities]
    try:
        matches = similar_students(profile, top_n=None, preferred_cities=cities)
    except AlumniDataError:
        return AlumniResults(status="unavailable")

    result = AlumniResults()
    by_role: dict[str, list[str]] = defaultdict(list)
    match_rules = rules.alumni_matching
    cutoff = min(student.graduation_year or as_of.year, as_of.year)
    for match in matches:
        alumni = match.alumni
        if not alumni.grad_year.isdecimal() or int(alumni.grad_year) >= cutoff:
            continue
        if match.score < match_rules.minimum_similarity * 100 or not alumni.destinations:
            continue
        case_id = "alumni_" + sha256(alumni.id.encode()).hexdigest()[:24]
        roles = {
            ROLE_BY_POSITION[dest.position] for dest in alumni.destinations
            if dest.type in {"就业", "实习"} and dest.position in ROLE_BY_POSITION
        } & taxonomy.roles.keys()
        included = False
        for role in sorted(roles):
            if len(by_role[role]) < match_rules.top_cases_per_role:
                by_role[role].append(case_id)
                included = True
        if any(dest.type == "升学" for dest in alumni.destinations) and len(result.study_case_ids) < match_rules.top_cases_per_role:
            result.study_case_ids.append(case_id)
            included = True
        if not roles and any(dest.type != "升学" for dest in alumni.destinations) and len(result.other_case_ids) < match_rules.top_cases_per_role:
            result.other_case_ids.append(case_id)
            included = True
        if included:
            result.cases[case_id] = AlumniEvidence(
                case_id=case_id, graduation_year=int(alumni.grad_year), major=alumni.major,
                similarity=match.score, dimensions=match.dimensions, destinations=alumni.destinations,
            )
    result.direction_counts = [
        DirectionEvidence(role_id=role, label=taxonomy.roles[role].name, case_count=len(ids), case_ids=ids)
        for role, ids in by_role.items()
    ]
    return result


def _match_recruitment(student: StudentMatchProfile) -> RecruitmentResults:
    try:
        first_page, eligible, pending = collect_matches(student, [])
    except AppError as exc:
        if exc.code != "RECRUITMENT_UNAVAILABLE":
            raise
        return RecruitmentResults(status="unavailable")
    return RecruitmentResults(
        eligible_company_count=first_page.company_count, eligible_job_count=first_page.job_count,
        pending_job_count=first_page.pending_job_count, ineligible_job_count=first_page.ineligible_job_count,
        unranked_jobs=eligible, pending_jobs=pending,
    )


def _rank_recruitment(
    student: StudentMatchProfile, alumni: AlumniResults, recruitment: RecruitmentResults, rules: CareerRules,
) -> None:
    if alumni.status != "ok" or recruitment.status != "ok":
        return
    ranked = []
    unranked = []
    evidence = {
        direction.role_id: [(Fraction(alumni.cases[key].similarity, 100), key) for key in direction.case_ids]
        for direction in alumni.direction_counts
    }
    for match in recruitment.unranked_jobs:
        key, recommendation = score_job(student, match, evidence.get(match.job.role_id, []), rules.job_scoring)
        if recommendation.score is None:
            unranked.append(match)
        else:
            ranked.append((key, recommendation))
    ranked.sort(key=lambda item: item[0])
    recruitment.ranked_jobs = [item for _, item in ranked]
    recruitment.unranked_jobs = unranked


def _suggest(profile: ProfileEvidence, alumni: AlumniResults, recruitment: RecruitmentResults) -> AdviceResults:
    profile_ref = SourceRef(type="profile", id=profile.profile_id)
    items = []
    if alumni.direction_counts:
        direction = alumni.direction_counts[0]
        items.append(AdviceItem(
            title="可探索方向",
            text=f"可以先了解{direction.label}，并对照相似案例里的经历和去向。",
            source_refs=[profile_ref, SourceRef(type="case", id=direction.case_ids[0])],
        ))
    if recruitment.ranked_jobs:
        job = recruitment.ranked_jobs[0].match.job
        items.append(AdviceItem(
            title="当前可投岗位", text=f"可优先查看「{job.title}」的岗位要求和投递安排。",
            source_refs=[profile_ref, SourceRef(type="job", id=job.job_id)],
        ))
    elif recruitment.unranked_jobs:
        job = recruitment.unranked_jobs[0].job
        items.append(AdviceItem(
            title="符合硬性条件的岗位", text=f"可查看「{job.title}」的招聘要求。综合评分暂未产生。",
            source_refs=[profile_ref, SourceRef(type="job", id=job.job_id)],
        ))
    if recruitment.pending_jobs:
        job = recruitment.pending_jobs[0].job
        items.append(AdviceItem(
            title="投递前核实", text=f"「{job.title}」仍有硬性条件待确认，核实后再判断是否可投。",
            source_refs=[profile_ref, SourceRef(type="job", id=job.job_id)],
        ))
    items.append(AdviceItem(
        title="下一步准备", text="可以请学生挑一段已有的项目或实习经历，整理自己完成的工作和可核实的成果。",
        source_refs=[profile_ref],
    ))
    return AdviceResults(items=items)


async def recommend_jobs(student_id: str, user: CurrentUser, request_id: str) -> CareerRecommendation:
    config = settings()
    if (config.app_env, config.data_mode, config.recruitment_backend, config.identity_mode) != ("dev", "mock", "mock", "mock"):
        raise AppError(503, "CAREER_MVP_UNAVAILABLE", "就业推荐 MVP 需要开发环境的 Mock 数据和身份")

    profile = await run_in_threadpool(get_profile, student_id, user)
    student = to_match_profile(profile)
    snapshot = (await run_in_threadpool(load_mock)).fixed_profiles
    as_of = config.recruitment_as_of or student.profile_as_of
    if snapshot is None or as_of is None or not student.dataset_version:
        raise AppError(503, "CAREER_MVP_UNAVAILABLE", "就业推荐 MVP 缺少版本化画像或快照日期")
    rules = await run_in_threadpool(load_career_rules, config.mock_dir)
    evidence = ProfileEvidence(
        **student.model_dump(), name=profile.name, major=profile.major, degree=profile.degree,
        skills=profile.skills, certificates=profile.certificates, projects=profile.projects, internships=profile.internships,
    )
    alumni, recruitment = await gather(
        run_in_threadpool(_match_alumni, profile, student, snapshot.taxonomy, as_of, rules),
        run_in_threadpool(_match_recruitment, student),
    )
    _rank_recruitment(student, alumni, recruitment, rules)
    status = "complete" if alumni.status == recruitment.status == "ok" else "partial"
    await run_in_threadpool(
        audit.record, user.id, "career.recommend_jobs", "student", student_id, {"status": status},
    )
    return CareerRecommendation(
        request_id=request_id, status=status, as_of=as_of, dataset_version=student.dataset_version,
        rule_version=rules.version, profile=evidence, alumni=alumni, recruitment=recruitment,
        advice=_suggest(evidence, alumni, recruitment),
    )


@router.post(
    "/recommendations", response_model=CareerRecommendation,
    summary="鹏程就业推荐 MVP（共享画像、往届案例、岗位筛选与建议）",
    responses=error_responses(401, 403, 404, 503),
)
async def recommendations(req: RecommendationRequest, user: Annotated[CurrentUser, Depends(get_current_user)]):
    return await recommend_jobs(req.student_id, user, REQUEST_ID.get())
