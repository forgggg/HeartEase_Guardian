import json
from pathlib import PureWindowsPath
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.config import Settings, settings
from app.data.dependencies import academic_source
from app.data.mock_source import MockAcademicDataSource
from app.domain.academic.indicators import calculate_indicators
from app.domain.fenghuo import evaluate_rules
from app.domain.fenghuo_document import MAX_UPLOAD_BYTES, read_document
from app.domain.fenghuo_draft import RuleDraft, make_draft
from app.errors import AppError
from app.schemas.fenghuo import WarningReviewRequest
from app.schemas.responses import WarningResult
from app.storage.fenghuo_rule_store import Publication, RuleStore
from app.storage.warning_store import WarningRecord, WarningStore

router = APIRouter(prefix="/api/v1/agents/fenghuo", tags=["烽火"])


def mock_identity(current: Settings) -> dict:
    if current.app_env != "dev" or not current.fenghuo_mock_identity_file.is_file():
        return {}
    identity = json.loads(current.fenghuo_mock_identity_file.read_text(encoding="utf-8"))
    return identity if identity.get("mode") == "mock" else {}


def administrator(
    user_id: str = Header(default="", alias="X-User-Id"),
    current: Settings = Depends(settings),
) -> str:
    user = mock_identity(current).get("users", {}).get(user_id)
    if not user or user.get("role") != "admin":
        raise AppError(403, "FENGHUO_ADMIN_REQUIRED", "需要烽火演示管理员身份")
    return user_id


def extract_and_save(filename: str, content: bytes, current: Settings) -> RuleDraft:
    draft = make_draft(filename, read_document(filename, content), current)
    RuleStore(current.var_dir).save(draft)
    return draft


@router.post(
    "/rules/drafts",
    status_code=201,
    openapi_extra={"requestBody": {"required": True, "content": {
        "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
    }}},
)
async def upload_draft(
    request: Request,
    filename: str = Query(min_length=1, max_length=200),
    current: Settings = Depends(settings),
    _admin: str = Depends(administrator),
) -> RuleDraft:
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_UPLOAD_BYTES:
            raise AppError(413, "FENGHUO_DOCUMENT_TOO_LARGE", "制度文件最多支持 5 MiB")
        content.extend(chunk)
    return await run_in_threadpool(extract_and_save, PureWindowsPath(filename).name, bytes(content), current)


@router.get("/rules/drafts/{draft_id}")
def get_draft(
    draft_id: str, current: Settings = Depends(settings), _admin: str = Depends(administrator),
) -> RuleDraft:
    return RuleStore(current.var_dir).get(draft_id)


@router.get("/rules/drafts/{draft_id}/preview")
def preview_draft(
    draft_id: str,
    student_id: str,
    term: str,
    current: Settings = Depends(settings),
    _admin: str = Depends(administrator),
) -> WarningResult:
    draft = RuleStore(current.var_dir).get(draft_id)
    if draft.ruleset is None:
        raise AppError(409, "FENGHUO_DRAFT_BLOCKED", "草稿没有完整可执行的规则集")
    facts = MockAcademicDataSource(current.data_file).get_facts(student_id, term)
    if facts is None:
        raise AppError(404, "STUDENT_NOT_FOUND", "未找到 Mock 学生")
    return evaluate_rules(
        draft.ruleset, facts=calculate_indicators(facts).model_dump(), term=term,
    )


class PublishRequest(BaseModel):
    confirmed: Literal[True]


@router.post("/rules/drafts/{draft_id}/publish")
def publish_draft(
    draft_id: str,
    _confirmation: PublishRequest,
    current: Settings = Depends(settings),
    admin: str = Depends(administrator),
) -> Publication:
    return RuleStore(current.var_dir).publish(draft_id, admin)


@router.get("/rules/active")
def active_rules(
    current: Settings = Depends(settings), _admin: str = Depends(administrator),
) -> Publication | None:
    return RuleStore(current.var_dir).active()


def authorized_warning(store: WarningStore, record_id: str, counselor_id: str, current: Settings) -> WarningRecord:
    record = store.get(record_id)
    if record.student_id is None or not academic_source(current).is_authorized(counselor_id, record.student_id):
        raise AppError(403, "WARNING_ACCESS_DENIED", "无权访问该学生的预警记录")
    return record


@router.get("/warnings/{record_id}")
def get_warning(record_id: str, counselor_id: str, current: Settings = Depends(settings)) -> WarningRecord:
    return authorized_warning(WarningStore(current.var_dir), record_id, counselor_id, current)


@router.post("/warnings/{record_id}/review")
def review_warning(
    record_id: str, review: WarningReviewRequest, current: Settings = Depends(settings),
) -> WarningRecord:
    store = WarningStore(current.var_dir)
    authorized_warning(store, record_id, review.counselor_id, current)
    return store.review(record_id, review)
