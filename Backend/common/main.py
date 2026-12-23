"""Build the system chat app and manage its shared services and background tasks."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from math import ceil
from typing import Literal

import httpx
from fastapi import FastAPI, Response
from starlette.concurrency import run_in_threadpool

from ..changfeng.alerts import AlertCenter
from ..changfeng.demo import demo_semantic_review
from ..changfeng.harness import (
    AcademicService,
    CareerService,
    Harness,
    RecordReader,
)
from ..changfeng.conversation import ConversationModel, TextConversationModel
from ..changfeng.reply_model import ReplyModel, TextReplyModel
from ..database.application import Application, DatabaseUnavailable
from ..database.chat import MySQLChatStore
from ..database.directory import DatabaseIdentity, Directory, DirectoryTransport
from ..database.mysql import load_datasource
from ..database.yiban import YibanDirectory
from ..intent.llm import TextModelRecognizer
from ..intent.service import ModelRecognizer
from ..moderation.local_review import LocalReviewDetector
from ..moderation.ollama import OllamaReviewer
from ..moderation.review import ContentReviewer, SemanticReviewer
from ..moderation.review import ReviewRequest as ReviewRequest
from ..moderation.volcengine import VolcengineReviewer
from ..progress import StepUpdate
from ..text_model import TextModelClient, TextModelSettings
from ..wendian.notices import MockNotices
from .api import register_api
from .auth import get_counselor as get_counselor
from .auth import register_auth
from .config import Settings
from .history import HistoryService
from .identity import (
    Authentication,
    AuthFailure,
    IdentitySource,
    Login,
    MockIdentitySource,
)
from .model_policy import (
    conversation_projection,
    guard_client,
    intent_projection,
    reply_projection,
    review_projection,
)
from .models import (
    CitationCheck,
    SendMessage,
    TurnHandler,
)
from .store import ChatStore, SQLiteChatStore, Turn
from .workflow import ChatWorkflow, TurnProgress

logger = logging.getLogger(__name__)
POLL_INTERVAL = 0.2
KEEP_ALIVE_SECONDS = 5
CHUNK_SIZE = 24
CHUNK_INTERVAL = 0.025
MAX_PACED_CHUNKS = 24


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
    reviewer = VolcengineReviewer(**fields, timeout=config.review_timeout_seconds)
    guard_client(reviewer.http, config.model_policy_file, "review", cloud_review=True)
    return reviewer


def configure_ollama(config: Settings) -> OllamaReviewer:
    model = config.review_ollama_model.strip()
    if config.review_ollama_base_url is None or not model:
        raise ValueError("Ollama 审核需要配置 CHANGFENG_REVIEW_OLLAMA_BASE_URL 和 CHANGFENG_REVIEW_OLLAMA_MODEL")
    reviewer = OllamaReviewer(base_url=str(config.review_ollama_base_url), model=model,
                              timeout=config.review_timeout_seconds, keep_alive=config.ollama_keep_alive_seconds)
    guard_client(reviewer.http, config.model_policy_file, "review")
    return reviewer


def configure_text_client(config: Settings, stage: Literal["intent", "reply"]) -> TextModelClient:
    spec = TextModelSettings(model=config.text_model) if config.text_model else TextModelSettings()
    if config.text_model_reasoning_effort is not None:
        spec.reasoning_effort = config.text_model_reasoning_effort
    timeout = config.intent_model_timeout_seconds if stage == "intent" else config.reply_model_timeout_seconds
    client = TextModelClient(spec, timeout, stage=stage, ollama_num_ctx=config.ollama_text_num_ctx,
                             ollama_keep_alive=config.ollama_keep_alive_seconds)
    guard_client(client.client, config.model_policy_file, stage)
    return client


def create_app(
    settings: Settings | None = None,
    *,
    identity_source: IdentitySource | None = None,
    verify_credential: Callable[[str], str | None] | None = None,
    store: ChatStore | None = None,
    handle_turn: TurnHandler | None = None,
    check_citations: CitationCheck | None = None,
    notices: MockNotices | None = None,
    semantic_review: SemanticReviewer | None = None,
    intent_model: ModelRecognizer | None = None,
    reply_model: ReplyModel | None = None,
    conversation_model: ConversationModel | None = None,
    academic_transport: httpx.AsyncBaseTransport | None = None,
    career_transport: httpx.AsyncBaseTransport | None = None,
    record_reader: RecordReader | None = None,
) -> FastAPI:
    config = settings if settings is not None else Settings()
    # Also validate prebuilt settings passed through model_copy or a test factory.
    config.validate_review_environment()
    mysql = config.data_source == "mysql"
    yiban = config.data_source == "yiban"
    directory_mode = mysql or yiban
    if (config.auth_mode == "yiban_test") != yiban:
        raise ValueError("远端测试目录仅可配合独立联调身份使用")
    managed = mysql and config.env == "prod"
    if config.auth_mode == "campus" and not managed:
        raise ValueError("校方登录只允许使用受管应用库")
    if directory_mode:
        if any(x is not None for x in (store, identity_source, handle_turn, notices, academic_transport,
                                      career_transport, record_reader)) or config.demo_reply:
            raise ValueError("MySQL 模式不能混用外部数据适配器或演示回答")
    if yiban:
        if (config.env != "dev" or not config.intent_preview or config.review_provider != "ollama"
                or verify_credential is not None):
            raise ValueError("远端测试目录需要开发环境、独立登录、本地审核和意图识别")
        live_directory = YibanDirectory(load_datasource(config.yiban_source_config), config.yiban_access_file,
                                        plaintext=config.yiban_test_allow_plaintext)
        identity_source = live_directory
        mapping = {live_directory.actor: live_directory.actor}
        config = config.model_copy(update={"campus_actors": list(mapping), "dev_tokens": {}, "mysql_test_tokens": {}})
    if mysql:
        if managed:
            if (config.auth_mode != "campus" or not verify_credential or config.dev_tokens or config.mysql_test_tokens
                    or not config.campus_actors or config.review_provider != "ollama"
                    or not config.retention_seconds):
                raise ValueError("正式环境需要校方登录校验、准入清单、本地审核与明确的留存期")
        elif config.auth_mode != "mock" or not config.mysql_test_tokens or not config.intent_preview:
            raise ValueError("测试库需要开发环境、模拟登录和已配置的测试主体")
        if not managed:
            # Pydantic merges dictionary values across both .env files and the OS.
            # Never let old SQLite login tokens participate in the MySQL stack.
            config = config.model_copy(update={"dev_tokens": config.mysql_test_tokens})
        actors = config.campus_actors if managed else config.dev_tokens
        mapping = {key: key for key in actors}
        application = Application.load(config.application_config, synthetic=not managed)
        identity_source = DatabaseIdentity(application)
        store = MySQLChatStore(application, config.retention_seconds)
    source = identity_source if identity_source is not None else MockIdentitySource(config.mock_identity_file)
    auth = Authentication(config, source)
    if yiban:
        auth.verify_credential = live_directory.verify
    elif managed:
        auth.verify_credential = verify_credential
    storage = store if store is not None else SQLiteChatStore(config.db_path, config.retention_seconds)
    intent_enabled = managed or (config.env == "dev" and config.intent_preview and handle_turn is None)
    if intent_enabled and not directory_mode and notices is None:
        notices = MockNotices(config.dev_tokens)
    demo_enabled = config.env == "dev" and config.demo_reply and handle_turn is None and not intent_enabled
    clients: list[httpx.AsyncClient] = []
    academic = None
    career = None
    if directory_mode:
        transport = DirectoryTransport(directory=live_directory) if yiban else DirectoryTransport(application)
        directory_client = httpx.AsyncClient(base_url="http://directory.invalid/", trust_env=False,
                                             transport=transport)
        clients.append(directory_client)
        if mysql:
            academic = AcademicService(directory_client, mapping, config.academic_timeout_seconds,
                                       config.academic_concurrency, authority=auth.authority)
            academic.managed_directory = True
        career = CareerService(directory_client, mapping, config.career_timeout_seconds,
                               config.career_concurrency, authority=auth.authority)
        career.managed_directory = True
        career.live_directory = yiban
    elif intent_enabled and config.academic_base_url is not None:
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
            authority=auth.authority,
        )
    if not directory_mode and intent_enabled and config.career_base_url is not None:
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
            authority=auth.authority,
        )
    harness = (Harness(academic, career, record_reader, config.record_timeout_seconds)
               if academic or career or record_reader else None)
    if harness:
        harness.allow_demo = not directory_mode
    alerts = (AlertCenter(academic, storage, config.fenghuo_scan_interval_seconds,
                          set(config.campus_actors if managed else config.dev_tokens),
                          can_scan=auth.can_scan)
              if academic and not yiban and isinstance(storage, (SQLiteChatStore, MySQLChatStore)) else None)
    text_clients: list[TextModelClient] = []
    use_intent_client = intent_enabled and config.intent_model_enabled and intent_model is None
    use_reply_client = intent_enabled and config.reply_model_enabled and reply_model is None
    if use_intent_client:
        client = configure_text_client(config, "intent")
        text_clients.append(client)
        intent_model = TextModelRecognizer(client, semantic_routing=config.intent_routing_version == "v2")
    if use_reply_client:
        client = configure_text_client(config, "reply")
        text_clients.append(client)
        reply_model = TextReplyModel(client)
        if conversation_model is None:
            conversation_model = TextConversationModel(client)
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
    if semantic_review is not None:
        semantic_review = review_projection(semantic_review)
    if intent_model is not None:
        intent_model = intent_projection(intent_model)
    if conversation_model is not None:
        conversation_model = conversation_projection(conversation_model)
    if reply_model is not None:
        reply_model = reply_projection(reply_model)
    reviewer = ContentReviewer(
        LocalReviewDetector.from_file(), semantic_review, config.review_timeout_seconds,
        rules_only=config.review_provider == "rules-only",
    )
    running: set[asyncio.Task[None]] = set()
    active_stages: dict[str, TurnProgress] = {}

    async def expire_history(db: SQLiteChatStore | MySQLChatStore) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                await run_in_threadpool(db.purge_expired)
            except Exception as exc:
                logger.error("Chat retention sweep failed (%s)", type(exc).__name__)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        sweep = None
        scans = None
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
            if isinstance(storage, (SQLiteChatStore, MySQLChatStore)) and storage.retention_seconds:
                sweep = asyncio.create_task(expire_history(storage))
            if alerts:
                await run_in_threadpool(alerts.initialize)
                scans = asyncio.create_task(alerts.run())
            yield
        finally:
            if scans:
                scans.cancel()
                await asyncio.gather(scans, return_exceptions=True)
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
    register_auth(app, auth)

    @app.exception_handler(DatabaseUnavailable)
    async def database_failure(_request, _exc):
        return Response('{"detail":"数据服务暂时不可用。"}', status_code=503,
                        media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.get("/health", include_in_schema=False)
    async def health():
        return {"status": "ok", "service": "common"}

    if config.env == "dev" or mysql:
        @app.get("/health/ready", include_in_schema=False)
        async def student_data_ready(response: Response):
            if yiban:
                try:
                    await run_in_threadpool(live_directory.check)
                    ready = True
                except (ValueError, DatabaseUnavailable):
                    ready = False
                response.headers["Cache-Control"] = "no-store"
                response.status_code = 200 if ready else 503
                return {"status": "ok" if ready else "degraded", "data_source": "yiban",
                        "session_store": "sqlite", "transport": "plaintext-test" if live_directory.plaintext else "tls",
                        "checks": {"directory": "ok" if ready else "unavailable"}}
            # This is the readiness of the full local stack. Standalone chat
            # remains available even if an optional service is missing.
            async def probe(service):
                return await service.check_availability() if service else "not_configured"

            xh, pc = await asyncio.gather(probe(academic), probe(career))
            ready = xh == pc == "ok"
            extra = {}
            if mysql:
                try:
                    extra["directory"] = await run_in_threadpool(Directory(application).freshness)
                except (ValueError, DatabaseUnavailable):
                    ready = False
            response.headers["Cache-Control"] = "no-store"
            response.status_code = 200 if ready else 503
            return {"status": "ok" if ready else "degraded", "checks": {"academic": xh, "career": pc}, **extra}

    history = HistoryService(
        auth=auth, storage=storage, config=config, harness=harness, academic=academic, career=career,
        intent_enabled=intent_enabled, notices=notices, check_citations=check_citations,
    )
    workflow = ChatWorkflow(
        auth=auth, config=config, storage=storage, history=history, reviewer=reviewer,
        handle_turn=handle_turn, harness=harness, intent_enabled=intent_enabled, demo_enabled=demo_enabled,
        intent_model=intent_model, reply_model=reply_model, conversation_model=conversation_model,
        notices=notices, active_stages=active_stages,
    )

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

        # A directory summary promises rows that are fetched only at delivery.
        # Publish the authorized projection atomically, including on replay.
        projected = bool(turn.result.profile_view)
        item = await history.history_item(owner_id, turn, for_display=projected)
        if projected and item.reply is not None:
            yield sse("delta", {"message_id": item.reply.message_id, "text": item.reply.text})
        elif item.reply is not None:
            protected = bool(item.protected_subject_refs or item.reply.citations or item.derived)
            next_check = clock() + 0.25
            text = item.reply.text
            chunk_size = max(CHUNK_SIZE, ceil(len(text) / MAX_PACED_CHUNKS)) if was_processing else CHUNK_SIZE
            for start in range(0, len(text), chunk_size):
                if protected and clock() >= next_check:
                    turn = await run_in_threadpool(storage.get_turn, turn.request_id)
                    item = await history.history_item(owner_id, turn)
                    if item.reply is None:
                        break
                    next_check = clock() + 0.25
                end = start + chunk_size
                yield sse("delta", {"message_id": item.reply.message_id, "text": text[start:end]})
                if was_processing and end < len(text):
                    await asyncio.sleep(CHUNK_INTERVAL)
            if protected and item.reply is not None:
                turn = await run_in_threadpool(storage.get_turn, turn.request_id)
                item = await history.history_item(owner_id, turn)
        yield sse("done", item.model_dump(mode="json", exclude={"message"}, exclude_none=True))

    async def authorized_stream(
        login: Login, turn: Turn, started: bool, stages: TurnProgress | None,
    ) -> AsyncIterator[str]:
        frames = stream(login.principal.actor_id, turn, started, stages)
        try:
            async for frame in frames:
                # Check every frame, including replay and delivery-only fields.
                auth.check(login)
                yield frame
        except AuthFailure as exc:
            yield sse("done", {
                "session_id": turn.session_id, "request_id": turn.request_id,
                "client_message_id": turn.client_message_id,
                "status": "unavailable" if exc.status == 503 else "denied",
                "message_code": "auth_failed", "notice": exc.detail,
            })
        finally:
            await frames.aclose()

    async def submit(
        login: Login, session_id: str, message: SendMessage,
    ) -> tuple[str, AsyncIterator[str]]:
        counselor_id = login.principal.actor_id
        turn, started = await run_in_threadpool(
            storage.reserve, counselor_id, session_id, message, config.turn_timeout_seconds + 2,
        )
        stages = active_stages.get(turn.request_id)
        if started:
            stages = TurnProgress()
            active_stages[turn.request_id] = stages
            task = asyncio.create_task(workflow.process(login, turn, message, stages))
            running.add(task)
            task.add_done_callback(running.discard)

        return turn.request_id, authorized_stream(login, turn, started, stages)

    register_api(app, auth=auth, storage=storage, alerts=alerts, submit=submit, history=history.read)
    return app


app = create_app()
