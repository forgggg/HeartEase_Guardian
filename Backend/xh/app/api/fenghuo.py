from pathlib import PureWindowsPath
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.api.fenghuo_access import Administrator, AuditedRoute, Auditor, Reader, ReviewCounselor, grants_for
from app.storage.fenghuo_audit import Event
from app.config import Settings, settings
from app.data.dependencies import academic_source
from app.data.mock_source import MockAcademicDataSource
from app.domain.academic.indicators import calculate_indicators
from app.domain.fenghuo import evaluate_rules
from app.domain.fenghuo_document import MAX_UPLOAD_BYTES, read_document
from app.domain.fenghuo_draft import RuleDraft, make_draft
from app.errors import AppError
from app.schemas.fenghuo import ReviewInput
from app.schemas.responses import WarningResult
from app.storage.fenghuo_rule_store import Publication, RuleStore, verify_draft
from app.storage.warning_store import WarningRecord, WarningStore

router = APIRouter(prefix="/api/v1/agents/fenghuo", tags=["烽火"], route_class=AuditedRoute)


def extract_and_save(filename: str, content: bytes, current: Settings, event: Event) -> RuleDraft:
    draft = make_draft(filename, read_document(filename, content), current)
    RuleStore(current.var_dir).save(draft, event)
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
    admin: Administrator,
    filename: str = Query(min_length=1, max_length=200),
    current: Settings = Depends(settings),
) -> RuleDraft:
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_UPLOAD_BYTES:
            raise AppError(413, "FENGHUO_DOCUMENT_TOO_LARGE", "制度文件最多支持 5 MiB")
        content.extend(chunk)
    return await run_in_threadpool(extract_and_save, PureWindowsPath(filename).name, bytes(content), current, admin)


@router.get("/rules/drafts/{draft_id}")
def get_draft(
    draft_id: str, admin: Administrator, current: Settings = Depends(settings),
) -> RuleDraft:
    draft = RuleStore(current.var_dir).get(draft_id)
    admin.version = draft.ruleset.version if draft.ruleset else None
    return draft


@router.get("/rules/drafts/{draft_id}/preview")
def preview_draft(
    draft_id: str,
    student_id: str,
    term: str,
    admin: Administrator,
    current: Settings = Depends(settings),
) -> WarningResult:
    draft = RuleStore(current.var_dir).get(draft_id)
    verify_draft(draft)
    admin.version = draft.ruleset.version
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
    admin: Administrator,
    current: Settings = Depends(settings),
) -> Publication:
    return RuleStore(current.var_dir).publish(draft_id, admin)


@router.get("/rules/active")
def active_rules(
    admin: Administrator, current: Settings = Depends(settings),
) -> Publication | None:
    published = RuleStore(current.var_dir).active()
    if published:
        admin.version = published.ruleset.version
    return published


@router.get("/warnings")
def warning_queue(
    reader: Reader, state: Literal["pending", "confirmed", "rejected"] = "pending",
    limit: int = Query(20, ge=1, le=100), before: str | None = Query(None, pattern=r"^[a-f0-9]{32}$"),
    current: Settings = Depends(settings),
) -> dict:
    source = academic_source(current, snapshot=True)
    return WarningStore(current.var_dir).queue(
        lambda sid: source.is_authorized(reader.actor, sid), state, limit, before,
    )


@router.get("/warnings/{record_id}")
def get_warning(record_id: str, reader: Reader, current: Settings = Depends(settings)) -> WarningRecord:
    record = WarningStore(current.var_dir).get(record_id)
    if not record.student_id or not academic_source(current).is_authorized(reader.actor, record.student_id):
        raise AppError(404, "WARNING_NOT_FOUND", "未找到可见记录")
    reader.version = record.warning.ruleset_version
    if record.review and record.review.counselor_id != reader.actor:
        record.review.note = ""
    return record


@router.post("/warnings/{record_id}/review")
def review_warning(
    record_id: str, review: ReviewInput, reviewer: ReviewCounselor, current: Settings = Depends(settings),
) -> WarningRecord:
    def still_authorized(sid: str) -> bool:
        # Re-check both the action and the student while holding the write transaction.
        _, can_review = grants_for(current, reviewer.actor)
        if not can_review:
            raise AppError(403, "ACCESS_DENIED", "当前账号无复核权限")
        return academic_source(current).is_authorized(reviewer.actor, sid)

    from app.api.casework import on_review
    record = WarningStore(current.var_dir).review(record_id, review, reviewer, still_authorized)
    return on_review(current, record)


@router.get("/audit")
def audit_log(
    auditor: Auditor, limit: int = Query(50, ge=1, le=100), before: int | None = Query(None, ge=1),
    target: str | None = Query(None, pattern=r"^[a-f0-9]{32}$"),
) -> dict:
    return auditor.history(before, limit, target)
