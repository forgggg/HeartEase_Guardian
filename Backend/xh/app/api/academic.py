from uuid import uuid4

from fastapi import APIRouter, Depends

from app.agents.assessment import TemplateAssessmentAgent
from app.agents.llm_assessment import DeepSeekAssessmentAgent
from app.agents.coordinator import RuleBasedAcademicCoordinator
from app.agents.profile import RuleBasedProfileAgent
from app.api.fenghuo_access import AuditedRoute, Reader
from app.errors import AppError
from app.config import Settings, settings
from app.data.dependencies import academic_source
from app.domain.academic.profile_service import AcademicProfileService
from app.domain.academic.service import AcademicService
from app.integrations.fenghuo import FenghuoAdapter, LocalFenghuoAdapter
from app.integrations.wendian import MockWendianAdapter
from app.schemas.agent_outputs import AcademicProfile
from app.schemas.integrations import FenghuoRequest
from app.schemas.requests import AcademicAnalyzeRequest, AcademicProfileRequest
from app.schemas.responses import AcademicAnalyzeResponse, AcademicWarningReport, HealthResponse, WarningResult
from app.storage.assessment_store import JsonAssessmentStore
from app.storage.profile_store import JsonAcademicProfileStore

router = APIRouter(route_class=AuditedRoute)


def get_fenghuo(current: Settings = Depends(settings)) -> FenghuoAdapter:
    return LocalFenghuoAdapter(current)


def get_service(
    current: Settings = Depends(settings), fenghuo: FenghuoAdapter = Depends(get_fenghuo),
) -> AcademicService:
    return AcademicService(
        current,
        academic_source(current),
        RuleBasedAcademicCoordinator(),
        RuleBasedProfileAgent(current.profile_decay_factor, current.profile_max_history_terms),
        MockWendianAdapter(),
        fenghuo,
        DeepSeekAssessmentAgent(current) if current.agent_mode == "llm" else TemplateAssessmentAgent(),
        JsonAssessmentStore(current.var_dir),
    )


def get_profile_service(current: Settings = Depends(settings)) -> AcademicProfileService:
    return AcademicProfileService(
        academic_source(current),
        RuleBasedProfileAgent(current.profile_decay_factor, current.profile_max_history_terms),
        JsonAcademicProfileStore(current.var_dir),
    )


class AcademicProfileResponse(AcademicProfile, AcademicWarningReport):
    pass


@router.get("/health", response_model=HealthResponse, tags=["元数据"])
def health() -> HealthResponse:
    return HealthResponse()


@router.post(
    "/api/v1/agents/academic/analyze",
    response_model=AcademicAnalyzeResponse,
    tags=["学业分析"],
    responses={
        403: {"description": "无数据权限"},
        404: {"description": "学生不存在"},
        409: {"description": "request_id与已有任务冲突"},
        503: {"description": "关键数据不可用"},
    },
)
def analyze(
    request: AcademicAnalyzeRequest, reader: Reader,
    service: AcademicService = Depends(get_service),
) -> AcademicAnalyzeResponse:
    if request.counselor_id != reader.actor:
        raise AppError(403, "UNAUTHORIZED_SCOPE", "请求身份不一致")
    response = service.analyze(request)
    reader.target, reader.version = response.warning.record_id, response.warning.ruleset_version
    return response


@router.post(
    "/api/v1/agents/academic/profile",
    response_model=AcademicProfileResponse,
    tags=["学业画像"],
    responses={
        403: {"description": "无数据权限"},
        404: {"description": "学生不存在"},
        409: {"description": "姓名对应多个学生，返回班级和学号候选项"},
        503: {"description": "关键数据不可用"},
    },
)
def profile(
    request: AcademicProfileRequest, reader: Reader,
    service: AcademicProfileService = Depends(get_profile_service),
    fenghuo: FenghuoAdapter = Depends(get_fenghuo),
) -> AcademicProfileResponse:
    if request.counselor_id != reader.actor:
        raise AppError(403, "UNAUTHORIZED_SCOPE", "请求身份不一致")
    result = service.get_or_refresh(reader.actor, request.student_ref)
    try:
        warning = fenghuo.detect(FenghuoRequest(
            request_id=f"profile-{uuid4().hex}", student_id=result.student.student_id, term=result.term,
            facts=result.indicators.model_dump(),
        ))
    except AppError:
        raise
    except Exception:
        warning = WarningResult.unavailable()
    reader.target, reader.version = warning.record_id, warning.ruleset_version
    return AcademicProfileResponse(**result.model_dump(), warning=warning)
