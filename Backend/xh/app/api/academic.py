from uuid import uuid4

from fastapi import APIRouter, Depends

from app.agents.assessment import TemplateAssessmentAgent
from app.agents.llm_assessment import DeepSeekAssessmentAgent
from app.agents.coordinator import RuleBasedAcademicCoordinator
from app.agents.profile import RuleBasedProfileAgent
from app.authorization import AnyStudentAuthorization, MockIdentityAuthorization
from app.config import Settings, settings
from app.data.excel_source import ExcelAcademicDataSource
from app.data.fallback_source import FallbackAcademicDataSource
from app.data.mock_source import MockAcademicDataSource
from app.domain.academic.profile_service import AcademicProfileService
from app.domain.academic.service import AcademicService
from app.integrations.fenghuo import FenghuoAdapter, configured_fenghuo, unknown_warning
from app.integrations.wendian import MockWendianAdapter
from app.schemas.agent_outputs import AcademicProfile
from app.schemas.integrations import FenghuoRequest
from app.schemas.requests import AcademicAnalyzeRequest, AcademicProfileRequest
from app.schemas.responses import AcademicAnalyzeResponse, AcademicWarningReport, HealthResponse
from app.storage.assessment_store import JsonAssessmentStore
from app.storage.profile_store import JsonAcademicProfileStore

router = APIRouter()


def academic_source(current: Settings) -> FallbackAcademicDataSource:
    mock = MockAcademicDataSource(current.data_file)
    authorization = AnyStudentAuthorization(MockIdentityAuthorization(current.mock_identity_file), mock)
    return FallbackAcademicDataSource(
        mock if current.academic_data_mode == "mock" else ExcelAcademicDataSource(current.academic_excel_dir),
        mock, authorization,
    )


def get_service(current: Settings = Depends(settings)) -> AcademicService:
    return AcademicService(
        current,
        academic_source(current),
        RuleBasedAcademicCoordinator(),
        RuleBasedProfileAgent(current.profile_decay_factor, current.profile_max_history_terms),
        MockWendianAdapter(),
        configured_fenghuo(current),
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


def get_fenghuo(current: Settings = Depends(settings)) -> FenghuoAdapter:
    return configured_fenghuo(current)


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
    request: AcademicAnalyzeRequest,
    service: AcademicService = Depends(get_service),
) -> AcademicAnalyzeResponse:
    return service.analyze(request)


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
    request: AcademicProfileRequest,
    service: AcademicProfileService = Depends(get_profile_service),
    fenghuo: FenghuoAdapter = Depends(get_fenghuo),
) -> AcademicProfileResponse:
    result = service.get_or_refresh(request.counselor_id, request.student_ref)
    try:
        warning = fenghuo.detect(FenghuoRequest(
            request_id=f"profile-{uuid4().hex}", student_id=result.student.student_id, term=result.term,
            facts=result.indicators.model_dump(), findings=[], regulations=[],
        ))
    except Exception:
        warning = unknown_warning("烽火预警检测不可用", "unavailable")
    return AcademicProfileResponse(**result.model_dump(), warning=warning)
