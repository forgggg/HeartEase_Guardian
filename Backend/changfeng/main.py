import asyncio
import hmac
import json
import logging
from math import ceil
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AnyHttpUrl, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.concurrency import run_in_threadpool

from ..wendian.notices import MockNotices
from ..intent.llm import TextModelRecognizer
from ..intent.service import ModelRecognizer
from ..moderation.local_review import LocalReviewDetector
from ..moderation.ollama import OllamaReviewer
from ..performance import measure_turn, record_step
from ..moderation.review import ContentReviewer, ReviewRequest, SemanticReviewer
from ..moderation.volcengine import VolcengineReviewer
from ..progress import Step, StepReporter, StepState, StepUpdate
from ..text_model import TextModelClient, TextModelSettings
from .career import CAREER_CITATION_TYPES
from .demo import demo_result, demo_semantic_review
from .harness import AcademicService, CareerService, Harness, RecordReader, ServiceUnavailable
from .intent_preview import SCOPES
from .models import (
    ChatHistory, Citation, HistoryItem, ProgressStage, PublishedTurn, SendMessage,
    SessionCreated, SessionState, TurnResult,
)
from .reply_model import ReplyModel, TextReplyModel
from .store import ChatStore, MessageConflict, SessionBusy, SessionNotFound, SQLiteChatStore, Turn
from .turn import run_intent_turn

DIRECTORY = Path(__file__).resolve().parent
logger = logging.getLogger(__name__)
bearer = HTTPBearer(auto_error=False)
NOTICES = {
    "revise": "请修改提问后重新发送。",
    "blocked": "这条消息或回复暂时无法展示。",
    "out_of_scope": "这个问题超出辅导员工作台的服务范围。",
    "denied": "当前没有权限查看该结果。",
    "no_evidence": "暂未找到可用的依据。",
    "unavailable": "服务暂时不可用，请稍后重新发送。",
}
REVIEW_NOTICES = {
    ("revise", "remove_contact"): "请删去完整手机号或邮箱，保留要咨询的事项后重新发送。",
    ("revise", "contact_context_needed"): "联系方式已隐藏。请补充学生姓名或要咨询的具体事项。",
    ("revise", "remove_personal_data"): "请删去不必要的个人信息，保留要咨询的事项后重新发送。",
    ("revise", "clarify_context"): "请说明想查询的校内通知或具体事项，然后重新发送。",
    ("unavailable", "review_unavailable"): "内容审核暂不可用，请稍后重新发送。",
}
BUSINESS_NOTICES = {
    "academic_unavailable": "学海暂时无法查询学业信息，请稍后重试。",
    "career_unavailable": "鹏程暂时无法提供就业推荐，请稍后重试。",
}
POLL_INTERVAL = 0.2
KEEP_ALIVE_SECONDS = 5
CHUNK_SIZE = 24
CHUNK_INTERVAL = 0.025
MAX_PACED_CHUNKS = 24
ProgressEvent = ProgressStage | StepUpdate


class TurnProgress:
    """Wake every local stream on a new step or a persisted result, including reconnects."""

    def __init__(self) -> None:
        self.events: list[ProgressEvent] = []
        self.changed = asyncio.Event()
        self.finished = False

    def append(self, event: ProgressEvent) -> None:
        self.events.append(event)
        self.changed.set()

    def finish(self) -> None:
        self.finished = True
        self.changed.set()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CHANGFENG_",
        env_file=(DIRECTORY.parents[1] / ".env", DIRECTORY / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Literal["dev", "prod"] = "dev"
    db_path: Path = DIRECTORY / "var" / "chat.sqlite3"
    retention_seconds: int | None = Field(default=None, ge=1)
    dev_tokens: dict[str, SecretStr] = Field(default_factory=dict)
    demo_reply: bool = False
    intent_preview: bool = False
    intent_model_enabled: bool = False
    intent_model_first: bool = False
    intent_model_timeout_seconds: float = Field(default=12, gt=0, le=45)
    reply_model_enabled: bool = False
    reply_model_timeout_seconds: float = Field(default=12, gt=0, le=45)
    text_model: str | None = None
    text_model_reasoning_effort: Literal["none", "low", "medium", "high"] | None = None
    ollama_text_num_ctx: int | None = Field(default=None, ge=4096, le=262144)
    ollama_keep_alive_seconds: int = Field(default=0, ge=0, le=1800)
    academic_base_url: AnyHttpUrl | None = None
    academic_harness_token: SecretStr = SecretStr("")
    academic_counselor_map: dict[str, str] = Field(default_factory=dict)
    academic_timeout_seconds: float = Field(default=3, gt=0, le=15)
    academic_concurrency: int = Field(default=4, ge=1, le=16)
    career_base_url: AnyHttpUrl | None = None
    career_harness_token: SecretStr = SecretStr("")
    career_counselor_map: dict[str, str] = Field(default_factory=dict)
    career_timeout_seconds: float = Field(default=4, gt=0, le=15)
    career_concurrency: int = Field(default=4, ge=1, le=16)
    record_timeout_seconds: float = Field(default=3, gt=0, le=15)
    turn_timeout_seconds: float = Field(default=30, gt=0, le=120)
    review_timeout_seconds: float = Field(default=5, gt=0, le=30)
    review_provider: Literal["local", "rules-only", "ollama", "volcengine"] = "local"
    review_ollama_base_url: AnyHttpUrl | None = None
    review_ollama_model: str = "qwen3guard:0.6b"
    review_volcengine_region: str = Field(default="", pattern=r"^(?:[a-z][a-z0-9]*(?:-[a-z0-9]+)+)?$")
    review_volcengine_app_id: str = ""
    review_volcengine_access_key: SecretStr = SecretStr("")
    review_volcengine_secret_key: SecretStr = SecretStr("")


@dataclass(frozen=True)
class TurnContext:
    counselor_id: str
    request_id: str
    session_id: str
    version: int
    state: SessionState
    history: list[HistoryItem]


TurnHandler = Callable[[SendMessage, TurnContext], Awaitable[PublishedTurn]]
CitationCheck = Callable[[str, list[Citation]], Awaitable[bool]]


def get_counselor(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> str:
    settings: Settings = request.app.state.settings
    if credentials is not None and settings.env == "dev":
        presented = credentials.credentials.encode()
        matching = [
            actor_id for actor_id, token in settings.dev_tokens.items()
            if token.get_secret_value() and hmac.compare_digest(presented, token.get_secret_value().encode())
        ]
        if len(matching) == 1:
            return matching[0]
    raise HTTPException(401, "请使用有效的辅导员身份登录", headers={"WWW-Authenticate": "Bearer"})


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def configure_volcengine(config: Settings) -> VolcengineReviewer:
    fields = {
        "region": config.review_volcengine_region,
        "app_id": config.review_volcengine_app_id.strip(),
        "access_key": config.review_volcengine_access_key.get_secret_value().strip(),
        "secret_key": config.review_volcengine_secret_key.get_secret_value().strip(),
    }
    missing = [f"CHANGFENG_REVIEW_VOLCENGINE_{name.upper()}" for name, value in fields.items() if not value]
    if missing:
        raise ValueError(f"火山引擎审核缺少配置项：{', '.join(missing)}")
    return VolcengineReviewer(**fields, timeout=config.review_timeout_seconds)


def configure_ollama(config: Settings) -> OllamaReviewer:
    model = config.review_ollama_model.strip()
    if config.review_ollama_base_url is None or not model:
        raise ValueError("Ollama 审核需要配置 CHANGFENG_REVIEW_OLLAMA_BASE_URL 和 CHANGFENG_REVIEW_OLLAMA_MODEL")
    return OllamaReviewer(base_url=str(config.review_ollama_base_url), model=model,
                          timeout=config.review_timeout_seconds, keep_alive=config.ollama_keep_alive_seconds)


def create_app(
    settings: Settings | None = None,
    *,
    store: ChatStore | None = None,
    handle_turn: TurnHandler | None = None,
    check_citations: CitationCheck | None = None,
    notices: MockNotices | None = None,
    semantic_review: SemanticReviewer | None = None,
    intent_model: ModelRecognizer | None = None,
    reply_model: ReplyModel | None = None,
    academic_transport: httpx.AsyncBaseTransport | None = None,
    career_transport: httpx.AsyncBaseTransport | None = None,
    record_reader: RecordReader | None = None,
) -> FastAPI:
    config = settings if settings is not None else Settings()
    storage = store if store is not None else SQLiteChatStore(config.db_path, config.retention_seconds)
    intent_enabled = config.env == "dev" and config.intent_preview and handle_turn is None
    if intent_enabled and notices is None:
        notices = MockNotices(config.dev_tokens)
    demo_enabled = config.env == "dev" and config.demo_reply and handle_turn is None and not intent_enabled
    clients: list[httpx.AsyncClient] = []
    academic = None
    career = None
    if intent_enabled and config.academic_base_url is not None:
        token = config.academic_harness_token.get_secret_value()
        if not token or not config.academic_counselor_map:
            raise ValueError("学海联调需要配置服务令牌和辅导员映射")
        academic_client = httpx.AsyncClient(
            base_url=str(config.academic_base_url), headers={"Authorization": f"Bearer {token}"},
            transport=academic_transport, timeout=config.academic_timeout_seconds, trust_env=False,
        )
        clients.append(academic_client)
        academic = AcademicService(
            academic_client, config.academic_counselor_map, config.academic_timeout_seconds, config.academic_concurrency,
        )
    if intent_enabled and config.career_base_url is not None:
        token = config.career_harness_token.get_secret_value()
        if not token or not config.career_counselor_map:
            raise ValueError("鹏程联调需要配置服务令牌和辅导员映射")
        career_client = httpx.AsyncClient(
            base_url=str(config.career_base_url), headers={"Authorization": f"Bearer {token}"},
            transport=career_transport, timeout=config.career_timeout_seconds, trust_env=False,
        )
        clients.append(career_client)
        career = CareerService(
            career_client, config.career_counselor_map, config.career_timeout_seconds, config.career_concurrency,
        )
    harness = (Harness(academic, career, record_reader, config.record_timeout_seconds)
               if academic or career or record_reader else None)
    text_clients: list[TextModelClient] = []
    use_intent_client = intent_enabled and config.intent_model_enabled and intent_model is None
    use_reply_client = intent_enabled and config.reply_model_enabled and reply_model is None
    if use_intent_client or use_reply_client:
        text_settings = TextModelSettings(model=config.text_model) if config.text_model else TextModelSettings()
        if config.text_model_reasoning_effort is not None:
            text_settings.reasoning_effort = config.text_model_reasoning_effort
        if use_intent_client:
            client = TextModelClient(text_settings, config.intent_model_timeout_seconds,
                                     stage="intent", ollama_num_ctx=config.ollama_text_num_ctx,
                                     ollama_keep_alive=config.ollama_keep_alive_seconds)
            text_clients.append(client)
            intent_model = TextModelRecognizer(client)
        if use_reply_client:
            client = TextModelClient(text_settings, config.reply_model_timeout_seconds,
                                     stage="reply", ollama_num_ctx=config.ollama_text_num_ctx,
                                     ollama_keep_alive=config.ollama_keep_alive_seconds)
            text_clients.append(client)
            reply_model = TextReplyModel(client)
    managed_reviewer = None
    if semantic_review is None:
        if config.review_provider == "ollama":
            managed_reviewer = configure_ollama(config)
        elif config.review_provider == "volcengine":
            managed_reviewer = configure_volcengine(config)
        elif demo_enabled and config.review_provider == "local":
            semantic_review = demo_semantic_review
        if managed_reviewer is not None:
            semantic_review = managed_reviewer
    reviewer = ContentReviewer(LocalReviewDetector.from_file(), semantic_review, config.review_timeout_seconds,
                               clarify_safe_topics=intent_enabled, rules_only=config.review_provider == "rules-only")
    running: set[asyncio.Task[None]] = set()
    active_stages: dict[str, TurnProgress] = {}

    async def expire_history(db: SQLiteChatStore) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                await run_in_threadpool(db.purge_expired)
            except Exception as exc:
                logger.error("Chat retention sweep failed (%s)", type(exc).__name__)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        sweep = None
        try:
            await run_in_threadpool(storage.initialize)
            if config.ollama_keep_alive_seconds:
                # Intent and reply share the same text model and options.
                warmups = []
                if text_clients:
                    warmups.append(text_clients[0].warmup())
                if isinstance(managed_reviewer, OllamaReviewer):
                    warmups.append(managed_reviewer.warmup())
                await asyncio.gather(*warmups)
            if isinstance(storage, SQLiteChatStore) and storage.retention_seconds:
                sweep = asyncio.create_task(expire_history(storage))
            yield
        finally:
            if sweep:
                sweep.cancel()
                await asyncio.gather(sweep, return_exceptions=True)
            if running:
                await asyncio.gather(*running, return_exceptions=True)
            if managed_reviewer is not None:
                await managed_reviewer.aclose()
            for text_client in text_clients:
                await text_client.aclose()
            for client in clients:
                await client.aclose()

    app = FastAPI(title="西理长风聊天 API", lifespan=lifespan)
    app.state.settings = config
    router = APIRouter(prefix="/v1/chat", tags=["长风会话"])

    @app.get("/", include_in_schema=False)
    async def preview() -> FileResponse:
        return FileResponse(DIRECTORY.parents[1] / "Frontend" / "changfeng.html")

    @app.exception_handler(RequestValidationError)
    async def bad_input(_request: Request, _error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "请求格式不正确"}, status_code=422)

    async def check_subjects(owner_id: str, refs: set[str], request_id: str, *, history: bool) -> set[str]:
        preview = {ref for ref in refs if ref.startswith("preview-")}
        visible = preview & SCOPES.get(owner_id, frozenset()) if intent_enabled else set()
        real = refs - preview
        available = tuple(service.namespace for service in harness.services.values()) if harness else ()
        if any(not ref.startswith(available) for ref in real):
            raise ServiceUnavailable
        if real:
            visible.update(await harness.visible_refs(owner_id, real, request_id, history=history))
        return visible

    async def visible_result(
        owner_id: str, result: PublishedTurn, request_id: str, visible_subjects: set[str] | None = None,
    ) -> PublishedTurn:
        # Never echo the question, task state, progress or citations on a denial.
        if result.status == "denied":
            return PublishedTurn(status="denied")
        refs = set(result.protected_subject_refs)
        if refs:
            if visible_subjects is None:
                visible_subjects = await check_subjects(owner_id, refs, request_id, history=False)
            if not refs.issubset(visible_subjects):
                return PublishedTurn(status="denied")
        if result.reply and result.reply.citations:
            # Career citations belong to the already revalidated recommendation snapshot.
            other = [c for c in result.reply.citations if not (
                career and any(ref.startswith("pc:") for ref in refs)
                and c.type in CAREER_CITATION_TYPES and c.source_ref.startswith("career:")
            )]
            school = [c for c in other if c.type == "school_notice"]
            if school:
                if not intent_enabled or notices is None:
                    raise ServiceUnavailable
                try:
                    allowed = await run_in_threadpool(notices.visible, owner_id, school)
                except Exception as exc:
                    raise ServiceUnavailable from exc
                if allowed is not True:
                    return PublishedTurn(status="denied")
                other = [c for c in other if c.type != "school_notice"]
            if other:
                if check_citations is None:
                    raise ServiceUnavailable
                try:
                    allowed = await asyncio.wait_for(check_citations(owner_id, other), config.turn_timeout_seconds)
                except Exception as exc:
                    raise ServiceUnavailable from exc
                if type(allowed) is not bool:
                    raise ServiceUnavailable
                if not allowed:
                    return PublishedTurn(status="denied")
        return result

    async def history_item(
        owner_id: str, turn: Turn, visible_subjects: set[str] | None = None,
    ) -> HistoryItem:
        if turn.result is None:
            raise ValueError("未发布的轮次不能进入历史")
        try:
            result = await visible_result(owner_id, turn.result, turn.request_id, visible_subjects)
        except ServiceUnavailable:
            result = PublishedTurn(status="unavailable")
        else:
            if result.status == "denied" and turn.result.status != "denied":
                await run_in_threadpool(storage.redact_revoked, owner_id, turn)
        notice = REVIEW_NOTICES.get((result.status, result.review_reason))
        notice = notice or BUSINESS_NOTICES.get(result.business_notice) or NOTICES.get(result.status)
        return HistoryItem(
            session_id=turn.session_id,
            request_id=turn.request_id,
            client_message_id=turn.client_message_id,
            status=result.status,
            message=result.approved_message,
            reply=result.reply,
            missing_fields=result.missing_fields,
            processing_steps=result.processing_steps if result.status != "denied" else [],
            protected_subject_refs=result.protected_subject_refs,
            notice=notice if result.reply is None else None,
            message_code="contact_context_needed" if result.review_reason == "contact_context_needed" else None,
        )

    async def history_items(owner_id: str, turns: list[Turn], request_id: str) -> list[HistoryItem]:
        refs = {ref for turn in turns if turn.result for ref in turn.result.protected_subject_refs}
        try:
            visible = await check_subjects(owner_id, refs, request_id, history=True)
        except ServiceUnavailable:
            # Retry separately so an outage in one service cannot erase another service’s records.
            visible = None
        return [await history_item(owner_id, turn, visible) for turn in turns]

    async def review_output(turn: Turn, result: PublishedTurn, report_step: StepReporter) -> PublishedTurn:
        reply = result.reply
        if reply is None:
            return result
        content = {"text": reply.text}
        for index, citation in enumerate(reply.citations):
            for field, value in citation.model_dump(include={"title", "locator", "version"}, exclude_none=True).items():
                content[f"citations.{index}.{field}"] = value
        content.update({f"missing_fields.{index}": field for index, field in enumerate(result.missing_fields)})
        reviewed = await reviewer.review(ReviewRequest(
            turn.request_id, "output", content, approved_question=result.approved_message,
        ), report_step=report_step)
        if reviewed.approved_content is None:
            return PublishedTurn(
                status="unavailable" if reviewed.decision == "unavailable" else "blocked",
                approved_message=None if result.protected_subject_refs else result.approved_message,
                review_reason=reviewed.reason_code,
            )
        return result.model_copy(update={"reply": reply.model_copy(update={"text": reviewed.approved_content["text"]})})

    async def process(owner_id: str, turn: Turn, message: SendMessage, stages: TurnProgress) -> None:
        steps: dict[Step, StepUpdate] = {}

        def report_step(step: Step, state: StepState) -> None:
            update = StepUpdate(step=step, state=state)
            if steps.get(step) != update:
                record_step(step, state)
                steps[step] = update
                stages.append(update)

        async def run() -> PublishedTurn:
            stages.append("input_review")
            reviewed = await reviewer.review(
                ReviewRequest(turn.request_id, "input", {"message": message.message}), report_step=report_step,
            )
            if reviewed.approved_content is None:
                decision = reviewed.decision
                return PublishedTurn(
                    status=decision if decision in ("revise", "unavailable") else "blocked",
                    review_reason=reviewed.reason_code,
                )
            approved_message = message.model_copy(update={"message": reviewed.approved_content["message"]})
            if intent_enabled and reviewed.reason_code == "clarify_context":
                # A safe bare topic must never pull the previous student's records into this turn.
                context = TurnContext(owner_id, turn.request_id, turn.session_id, 0, SessionState(), [])
                candidate = await run_intent_turn(
                    approved_message, context, topic_only=True, report_stage=stages.append, report_step=report_step,
                )
            elif handle_turn is None and not intent_enabled:
                candidate = demo_result(approved_message, turn.request_id) if demo_enabled else PublishedTurn(
                    status="unavailable",
                )
            else:
                snapshot = await run_in_threadpool(storage.snapshot, owner_id, turn.session_id)
                # Only the latest reply is a rewrite candidate. Never skip an inaccessible
                # answer to silently rewrite an older student's information.
                history = snapshot.history[-1:] if handle_turn is None else snapshot.history
                items = await history_items(owner_id, history, turn.request_id)
                state = snapshot.state
                if handle_turn is None:
                    if not items or not items[-1].reply:
                        state = SessionState()
                        items = []
                elif any(item.status == "denied" or (item.status == "unavailable" and old.result.reply)
                         for item, old in zip(items, history)):
                    state = SessionState()
                    items = []
                context = TurnContext(
                    counselor_id=owner_id,
                    request_id=turn.request_id,
                    session_id=turn.session_id,
                    version=snapshot.version,
                    state=state,
                    history=items,
                )
                if handle_turn is not None:
                    stages.append("handle_task")
                    candidate = await handle_turn(approved_message, context)
                else:
                    candidate = await run_intent_turn(
                        approved_message, context, intent_model, harness,
                        model_first=config.intent_model_first, reply_model=reply_model, notices=notices,
                        report_stage=stages.append,
                        report_step=report_step,
                    )
            result = candidate.model_copy(update={
                "approved_message": approved_message.message if candidate.approved_message is not None else None,
                "review_reason": None,
            })
            visible = await visible_result(owner_id, result, turn.request_id)
            if visible.reply is not None:
                stages.append("output_review")
            reviewed_result = await review_output(turn, visible, report_step)
            if reviewed_result.reply and (reviewed_result.protected_subject_refs or reviewed_result.reply.citations):
                return await visible_result(owner_id, reviewed_result, turn.request_id)
            return reviewed_result

        try:
            with measure_turn(turn.request_id) as metrics:
                result = await asyncio.wait_for(run(), timeout=config.turn_timeout_seconds)
                metrics.status = result.status
        except Exception as exc:
            logger.warning("Chat turn %s failed (%s)", turn.request_id, type(exc).__name__)
            result = PublishedTurn(status="unavailable")
            for update in tuple(steps.values()):
                if update.state == "running":
                    report_step(update.step, "unavailable")
        if result.status != "denied":
            result = result.model_copy(update={"processing_steps": list(steps.values())})
        try:
            await run_in_threadpool(storage.finish, turn, result)
        except Exception as exc:
            logger.error("Chat turn %s could not be saved (%s)", turn.request_id, type(exc).__name__)
        finally:
            active_stages.pop(turn.request_id, None)
            stages.finish()

    async def stream(
        owner_id: str, turn: Turn, started: bool, stages: TurnProgress | None,
    ) -> AsyncIterator[str]:
        was_processing = turn.result is None
        yield sse("accepted", {
            "session_id": turn.session_id,
            "client_message_id": turn.client_message_id,
            "request_id": turn.request_id,
            "status": "processing" if turn.result is None else "completed",
            "replayed": not started,
        })
        clock = asyncio.get_running_loop().time
        ping_at = clock() + KEEP_ALIVE_SECONDS
        stage_index = 0
        while True:
            if stages is None and was_processing:
                stages = active_stages.get(turn.request_id)
            while stages is not None and stage_index < len(stages.events):
                event = stages.events[stage_index]
                if isinstance(event, StepUpdate):
                    yield sse("step", {"request_id": turn.request_id, **event.model_dump()})
                else:
                    yield sse("progress", {"request_id": turn.request_id, "stage": event})
                stage_index += 1
            if turn.result is not None:
                break
            if stages is not None and not stages.finished:
                # No await between draining the log and clearing the notification.
                stages.changed.clear()
                try:
                    await asyncio.wait_for(stages.changed.wait(), timeout=max(0, ping_at - clock()))
                    continue
                except asyncio.TimeoutError:
                    turn = await run_in_threadpool(storage.get_turn, turn.request_id)
            else:
                if stages is None:  # Another worker owns the turn.
                    await asyncio.sleep(POLL_INTERVAL)
                turn = await run_in_threadpool(storage.get_turn, turn.request_id)
                if stages is not None and turn.result is None:
                    stages = None  # Persistence failed. Fall back to regular recovery polling.
            if turn.result is None and clock() >= ping_at:
                yield ": keep-alive\n\n"
                ping_at = clock() + KEEP_ALIVE_SECONDS

        item = await history_item(owner_id, turn)
        if item.reply is not None:
            protected = bool(item.protected_subject_refs or item.reply.citations)
            next_check = clock() + 0.25
            text = item.reply.text
            chunk_size = max(CHUNK_SIZE, ceil(len(text) / MAX_PACED_CHUNKS)) if was_processing else CHUNK_SIZE
            for start in range(0, len(text), chunk_size):
                if protected and clock() >= next_check:
                    turn = await run_in_threadpool(storage.get_turn, turn.request_id)
                    item = await history_item(owner_id, turn)
                    if item.reply is None:
                        break
                    next_check = clock() + 0.25
                end = start + chunk_size
                yield sse("delta", {"message_id": item.reply.message_id, "text": text[start:end]})
                if was_processing and end < len(text):
                    await asyncio.sleep(CHUNK_INTERVAL)
            if protected and item.reply is not None:
                turn = await run_in_threadpool(storage.get_turn, turn.request_id)
                item = await history_item(owner_id, turn)
        yield sse("done", item.model_dump(mode="json", exclude={"message"}, exclude_none=True))

    @router.post("/sessions", response_model=SessionCreated, status_code=201)
    async def create_session(counselor_id: Annotated[str, Depends(get_counselor)]) -> SessionCreated:
        session_id = await run_in_threadpool(storage.create_session, counselor_id)
        return SessionCreated(session_id=session_id, version=0)

    @router.post(
        "/sessions/{session_id}/messages",
        response_class=StreamingResponse,
        responses={
            200: {"description": "accepted、progress、step、delta 和 done 事件", "content": {
                "text/event-stream": {"schema": {"type": "string"}},
            }},
            401: {"description": "身份验证失败"},
            404: {"description": "会话不存在或不可访问"},
            409: {"description": "消息标识冲突或同一会话已有正在处理的消息"},
        },
    )
    async def send_message(
        session_id: str,
        message: SendMessage,
        counselor_id: Annotated[str, Depends(get_counselor)],
    ) -> StreamingResponse:
        try:
            turn, started = await run_in_threadpool(
                storage.reserve, counselor_id, session_id, message, config.turn_timeout_seconds + 2,
            )
        except SessionNotFound:
            raise HTTPException(404, "会话不存在或不可访问") from None
        except MessageConflict:
            raise HTTPException(409, "消息标识已用于不同内容") from None
        except SessionBusy:
            raise HTTPException(409, "该会话已有一条正在处理的消息") from None

        stages = active_stages.get(turn.request_id)
        if started:
            stages = TurnProgress()
            active_stages[turn.request_id] = stages
            task = asyncio.create_task(process(counselor_id, turn, message, stages))
            running.add(task)
            task.add_done_callback(running.discard)

        return StreamingResponse(
            stream(counselor_id, turn, started, stages),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
                "X-Request-ID": turn.request_id,
            },
        )

    @router.get("/sessions/{session_id}/messages", response_model=ChatHistory, response_model_exclude_none=True)
    async def get_history(
        session_id: str, response: Response, counselor_id: Annotated[str, Depends(get_counselor)],
    ) -> ChatHistory:
        response.headers["Cache-Control"] = "private, no-store"
        try:
            snapshot = await run_in_threadpool(storage.snapshot, counselor_id, session_id)
        except SessionNotFound:
            raise HTTPException(404, "会话不存在或不可访问") from None
        items = await history_items(counselor_id, snapshot.history, session_id)
        return ChatHistory(session_id=session_id, version=snapshot.version, items=items)

    app.include_router(router)
    return app


app = create_app()
