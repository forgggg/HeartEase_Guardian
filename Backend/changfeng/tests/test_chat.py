import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.concurrency import run_in_threadpool

from Backend.changfeng import main as chat_module
from Backend.changfeng.main import Settings, create_app
from Backend.changfeng.models import (
    ApprovedReply, Citation, PendingTask, PublishedTurn, SendMessage, SessionState,
)
from Backend.changfeng.store import SQLiteChatStore
from Backend.moderation.review import CONTACT_PLACEHOLDER, SemanticResult

OWNER = {"Authorization": "Bearer test-token-a"}
OTHER = {"Authorization": "Bearer test-token-b"}


async def allow_review(request):
    return SemanticResult(verdict="allow", reviewed_fields=request.content.keys(), risk_labels=set())


def settings(tmp_path, **overrides):
    return Settings(
        _env_file=None,
        db_path=tmp_path / "chat.sqlite3",
        dev_tokens={"teacher_a": "test-token-a", "teacher_b": "test-token-b"},
        **overrides,
    )


def create_session(client):
    response = client.post("/v1/chat/sessions", headers=OWNER)
    assert response.status_code == 201
    return f"/v1/chat/sessions/{response.json()['session_id']}/messages"


def events(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    result = []
    for frame in response.text.strip().split("\n\n"):
        if frame and not frame.startswith(":"):
            event, data = frame.split("\n", 1)
            result.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return result


def test_stream_replay_and_history_persist_across_restarts(tmp_path):
    config = settings(tmp_path, demo_reply=True)
    message = {"client_message_id": "message-1", "message": "你好，长风"}
    with TestClient(create_app(config)) as client:
        path = create_session(client)
        response = client.post(path, json=message, headers=OWNER)
        frames = events(response)
        assert frames[0][0] == "accepted"
        assert frames[0][1]["status"] == "processing"
        request_id = frames[0][1]["request_id"]
        assert request_id == response.headers["X-Request-ID"]
        assert [event for event, _ in frames[1:-1] if event != "step"] == ["progress", "progress", "delta", "delta"]
        assert [data["stage"] for event, data in frames if event == "progress"] == ["input_review", "output_review"]
        assert frames[-1][0] == "done"
        assert frames[-1][1]["status"] == "answered"
        assert "".join(data["text"] for event, data in frames if event == "delta") == frames[-1][1]["reply"]["text"]
        assert client.post(path, json={**message, "message": "changed"}, headers=OWNER).status_code == 409

    with TestClient(create_app(config)) as client:
        replay = events(client.post(path, json=message, headers=OWNER))
        assert replay[0][1]["replayed"] is True
        assert replay[-1] == frames[-1]
        history = client.get(path, headers=OWNER).json()
        assert history["version"] == 1
        assert history["items"] == [{**frames[-1][1], "message": message["message"]}]


def test_local_stream_reads_once_after_review_and_paces_long_text(tmp_path, monkeypatch):
    original = SQLiteChatStore.get_turn
    reads = []
    body = "这里是已经核对的学业资料。\n" * 100

    def counted(store, request_id):
        reads.append(request_id)
        return original(store, request_id)

    async def handle_turn(message, context):
        await asyncio.sleep(0.03)
        return PublishedTurn(
            status="answered", approved_message=message.message,
            reply=ApprovedReply(message_id="reply", text=body),
        )

    monkeypatch.setattr(SQLiteChatStore, "get_turn", counted)
    monkeypatch.setattr(chat_module, "POLL_INTERVAL", 0.001)
    with TestClient(create_app(settings(tmp_path), handle_turn=handle_turn, semantic_review=allow_review)) as client:
        path = create_session(client)
        question = {"client_message_id": "long", "message": "查学业"}
        frames = events(client.post(path, json=question, headers=OWNER))
        assert reads == [frames[0][1]["request_id"]]
        allowed = next(i for i, (event, data) in enumerate(frames) if event == "step"
                       and data["step"] == "output_decision" and data["state"] == "allowed")
        chunks = [(i, data["text"]) for i, (event, data) in enumerate(frames) if event == "delta"]
        assert allowed < chunks[0][0] and 1 < len(chunks) <= 24
        assert "".join(text for _, text in chunks) == frames[-1][1]["reply"]["text"] == body
        assert events(client.post(path, json=question, headers=OWNER))[-1] == frames[-1]
        assert len(reads) == 1


def test_owner_is_derived_from_credentials_and_other_sessions_are_hidden(tmp_path):
    with TestClient(create_app(settings(tmp_path))) as client:
        path = create_session(client)
        message = {"client_message_id": "message-1", "message": "你好，长风"}
        assert client.get(path, headers={"X-User-Id": "teacher_a"}).status_code == 401
        assert client.get(path, headers=OTHER).status_code == 404
        assert client.post(path, json=message, headers=OTHER).status_code == 404
        response = client.post(path, json={**message, "counselor_id": "teacher_b"}, headers=OWNER)
        assert response.status_code == 422
        assert "teacher_b" not in response.text
    with TestClient(create_app(settings(tmp_path, env="prod", demo_reply=True))) as client:
        assert client.post("/v1/chat/sessions", headers=OWNER).status_code == 401


def test_concurrent_retries_run_once_and_blocked_input_is_not_stored(tmp_path):
    started, release = Event(), Event()
    calls = []

    async def handle_turn(message, context):
        calls.append(context.request_id)
        started.set()
        assert await run_in_threadpool(release.wait, 5)
        return PublishedTurn(status="blocked")

    config = settings(tmp_path, turn_timeout_seconds=6)
    with TestClient(create_app(config, handle_turn=handle_turn, semantic_review=allow_review)) as client, ThreadPoolExecutor(2) as pool:
        path = create_session(client)
        message = {"client_message_id": "message-1", "message": "raw-input-not-cleared"}
        first = pool.submit(client.post, path, json=message, headers=OWNER)
        try:
            assert started.wait(2)
            assert client.post(path, json={**message, "client_message_id": "message-2"}, headers=OWNER).status_code == 409
            retry = pool.submit(client.post, path, json=message, headers=OWNER)
        finally:
            release.set()
        first_events, retry_events = events(first.result()), events(retry.result())
        assert len(calls) == 1
        assert [event for event, _ in first_events if event != "step"] == ["accepted", "progress", "progress", "done"]
        assert [data["stage"] for event, data in first_events if event == "progress"] == ["input_review", "handle_task"]
        assert first_events[-1] == retry_events[-1]
        assert first_events[-1][1]["status"] == "blocked"
        assert "message" not in client.get(path, headers=OWNER).json()["items"][0]
    with sqlite3.connect(config.db_path) as db:
        assert "raw-input-not-cleared" not in "\n".join(db.iterdump())


def test_reviewed_follow_up_is_persisted_and_visible_to_next_turn(tmp_path):
    async def handle_turn(message, context):
        if message.client_message_id == "message-1":
            return PublishedTurn(
                status="needs_info", approved_message="这名学生会不会延毕？",
                reply=ApprovedReply(message_id="clarification", text="请确认入学年级。"),
                missing_fields=["cohort"],
                session_update=SessionState(
                    subject_ref="student-ref",
                    pending_tasks=[PendingTask(task_id="risk", intent="academic_risk", missing_fields=["cohort"])],
                ),
            )
        assert context.version == 1
        assert context.state.subject_ref == "student-ref"
        assert context.state.pending_tasks[0].missing_fields == ["cohort"]
        assert context.history[0].reply.message_id == "clarification"
        return PublishedTurn(
            status="answered", approved_message=message.message,
            reply=ApprovedReply(message_id="answer", text="已收到补充信息。"),
        )

    config = settings(tmp_path)
    with TestClient(create_app(config, handle_turn=handle_turn, semantic_review=allow_review)) as client:
        path = create_session(client)
        response = client.post(
            path, json={"client_message_id": "message-1", "message": "这名学生会不会延毕？"}, headers=OWNER,
        )
        assert events(response)[-1][1]["missing_fields"] == ["cohort"]
    with TestClient(create_app(config, handle_turn=handle_turn, semantic_review=allow_review)) as client:
        response = client.post(path, json={"client_message_id": "message-2", "message": "2023级"}, headers=OWNER)
        assert events(response)[-1][1]["status"] == "answered"


def test_replay_rechecks_citations_before_sending_any_text(tmp_path):
    allowed = True

    async def check_citations(counselor_id, citations):
        return allowed and counselor_id == "teacher_a" and citations[0].source_ref == "private-rule-v1"

    async def handle_turn(message, context):
        return PublishedTurn(
            status="answered",
            approved_message=message.message,
            reply=ApprovedReply(
                message_id="reply",
                text="包含曾经授权的条款原文",
                citations=[Citation(type="document", title="私有条款", source_ref="private-rule-v1")],
            ),
        )

    app = create_app(
        settings(tmp_path), handle_turn=handle_turn, check_citations=check_citations, semantic_review=allow_review,
    )
    with TestClient(app) as client:
        path = create_session(client)
        message = {"client_message_id": "message-1", "message": "查我的资料"}
        assert events(client.post(path, json=message, headers=OWNER))[-1][1]["status"] == "answered"
        allowed = False
        replay = events(client.post(path, json=message, headers=OWNER))
        assert [event for event, _ in replay] == ["accepted", "done"]
        assert replay[-1][1]["status"] == "denied"
        assert replay[-1][1]["processing_steps"] == []
        assert "reply" not in client.get(path, headers=OWNER).json()["items"][0]


@pytest.mark.parametrize(("text", "status"), [
    ("查学校关于全国两会学习的通知", "answered"),
    ("全国两会", "revise"),
    ("你好，长风，手机号 13800138000", "answered"),
    ("用 13800138000 查询学生信息", "revise"),
])
def test_moderation_demo(tmp_path, text, status):
    with TestClient(create_app(settings(tmp_path, demo_reply=True))) as client:
        path = create_session(client)
        frames = events(client.post(path, json={"client_message_id": "demo", "message": text}, headers=OWNER))
        assert frames[-1][1]["status"] == status
        if status == "revise":
            assert [event for event, _ in frames if event != "step"] == ["accepted", "progress", "done"]
            assert frames[1][1]["stage"] == "input_review"
            assert "message" not in client.get(path, headers=OWNER).json()["items"][0]


def test_rules_only_keeps_both_local_checks_without_semantic_review(tmp_path):
    async def handle_turn(message, context):
        assert message.message == "查学业"
        return PublishedTurn(
            status="answered", approved_message=message.message,
            reply=ApprovedReply(message_id="reply", text="请联系 test@example.com"),
        )

    config = settings(tmp_path, review_provider="rules-only")
    with TestClient(create_app(config, handle_turn=handle_turn)) as client:
        path = create_session(client)
        for idx, text in enumerate(["用 13800138000 查询学生信息", "全国两会"]):
            message = {"client_message_id": str(idx), "message": text}
            assert events(client.post(path, json=message, headers=OWNER))[-1][1]["status"] == "revise"

        message = {"client_message_id": "ask", "message": "查学业，手机号 13800138000"}
        result = events(client.post(path, json=message, headers=OWNER))[-1][1]
        assert result["status"] == "answered"
        assert result["reply"]["text"] == f"请联系 {CONTACT_PLACEHOLDER}"
        assert {s["step"]: s["state"] for s in result["processing_steps"]} == {
            "input_rules": "redacted", "input_decision": "allowed",
            "output_rules": "redacted", "output_decision": "allowed",
        }


def test_requires_cloud_review_configuration_when_selected(tmp_path):
    config = settings(tmp_path, demo_reply=True, review_provider="volcengine")
    with pytest.raises(ValueError, match="CHANGFENG_REVIEW_VOLCENGINE_APP_ID"):
        create_app(config)


def test_ollama_mode_reviews_before_business_and_before_streaming(tmp_path, monkeypatch):
    question = "怎么查毕业要求？"
    prompts = []
    handled = []

    def send(request):
        prompt = json.loads(request.content)["prompt"]
        prompts.append(prompt)
        assert "13800138000" not in prompt and "test@example.com" not in prompt
        verdict = "Safety: Safe\nCategories: None"
        if "ASSISTANT: " in prompt:
            assert f"USER: {question}\n\nASSISTANT:" in prompt
            verdict += "\nRefusal: No"
        return httpx.Response(200, json={
            "model": "qwen3guard:0.6b", "done": True, "done_reason": "stop", "response": verdict,
        })

    async def handle_turn(message, context):
        handled.append(message.message)
        return PublishedTurn(
            status="answered", approved_message=message.message,
            reply=ApprovedReply(message_id="reply", text="请查教务处网站。"),
        )

    reviewer_class = chat_module.OllamaReviewer
    monkeypatch.setattr(
        chat_module, "OllamaReviewer", lambda **kw: reviewer_class(**kw, transport=httpx.MockTransport(send)),
    )
    config = settings(tmp_path, review_provider="ollama", review_ollama_base_url="http://ollama.test")
    with TestClient(create_app(config, handle_turn=handle_turn)) as client:
        path = create_session(client)
        for idx, (text, status, calls) in enumerate([
            (question, "answered", 2),
            (question + "，手机号 13800138000，邮箱 test@example.com", "answered", 4),
            ("全国两会", "revise", 5),
            ("用 13800138000 查学生信息", "revise", 5),
        ]):
            frames = events(client.post(path, json={"client_message_id": str(idx), "message": text}, headers=OWNER))
            result = frames[-1][1]
            assert result["status"] == status
            assert result.get("message_code") == ("contact_context_needed" if idx == 3 else None)
            assert len(prompts) == calls
            assert any(event == "delta" for event, _ in frames) == (status == "answered")
        history = client.get(path, headers=OWNER).json()["items"]
        assert [item.get("message") for item in history] == [question, question, None, None]
    assert handled == [question, question]
    with sqlite3.connect(config.db_path) as db:
        dump = "\n".join(db.iterdump())
        assert "13800138000" not in dump and "test@example.com" not in dump


def test_cloud_mode_reviews_both_sides_and_requests_context_for_bare_topic(tmp_path, monkeypatch):
    pytest.importorskip("volcenginesdkllmshield")
    sent = []

    def send(request):
        sent.append(json.loads(request.content)["Message"])
        return httpx.Response(200, json={
            "ResponseMetadata": {"RequestId": "fake-request"},
            "Result": {"MsgID": "fake-message", "Decision": {"DecisionType": 1}, "Degraded": False},
        })

    reviewer = chat_module.VolcengineReviewer
    monkeypatch.setattr(chat_module, "VolcengineReviewer", lambda **kw: reviewer(**kw, transport=httpx.MockTransport(send)))
    config = settings(
        tmp_path, demo_reply=True, review_provider="volcengine", review_volcengine_region="cn-beijing",
        review_volcengine_app_id="app-fake", review_volcengine_access_key="fake-ak", review_volcengine_secret_key="fake-sk",
    )
    with TestClient(create_app(config)) as client:
        path = create_session(client)
        for idx, (text, status) in enumerate([
            ("查学校关于全国两会学习的通知", "answered"), ("全国两会", "revise"),
        ]):
            frames = events(client.post(path, json={"client_message_id": str(idx), "message": text}, headers=OWNER))
            assert frames[-1][1]["status"] == status
    assert [message["Role"] for message in sent] == ["user", "assistant", "user"]


@pytest.mark.parametrize(("review_mode", "status"), [
    ("local_contact", "revise"),
    ("semantic_risk", "blocked"),
    ("missing_reviewer", "unavailable"),
])
def test_input_gate_runs_before_business_and_never_persists_rejected_input(tmp_path, review_mode, status):
    async def handle_turn(message, context):
        pytest.fail("未放行的提问不应进入业务流程")

    requested = []

    async def semantic_review(request):
        requested.append(request)
        assert request.findings == {"message": ()}
        return SemanticResult(verdict="risk", reviewed_fields={"message"}, risk_labels={"policy_violation"})

    text = "查手机号码 13800138000" if review_mode == "local_contact" else "无词库命中的测试文本"
    config = settings(tmp_path)
    app = create_app(
        config, handle_turn=handle_turn,
        semantic_review=semantic_review if review_mode != "missing_reviewer" else None,
    )
    with TestClient(app) as client:
        path = create_session(client)
        frames = events(client.post(path, json={"client_message_id": "input", "message": text}, headers=OWNER))
        assert [event for event, _ in frames if event != "step"] == ["accepted", "progress", "done"]
        assert frames[1][1]["stage"] == "input_review"
        assert frames[-1][1]["status"] == status
        steps = {entry["step"]: entry["state"] for entry in frames[-1][1]["processing_steps"]}
        if review_mode == "local_contact":
            assert steps == {"input_rules": "needs_info", "input_decision": "needs_info"}
        elif review_mode == "semantic_risk":
            assert steps == {"input_rules": "done", "input_semantic": "blocked", "input_decision": "blocked"}
        else:
            assert steps == {"input_rules": "done", "input_decision": "unavailable"}
        assert text not in client.get(path, headers=OWNER).text
    assert len(requested) == (1 if review_mode == "semantic_risk" else 0)
    with sqlite3.connect(config.db_path) as db:
        assert text not in "\n".join(db.iterdump())


@pytest.mark.parametrize(("review_mode", "status"), [
    ("allow", "answered"),
    ("risk", "blocked"),
    ("insufficient_context", "blocked"),
    ("partial", "unavailable"),
    ("invalid_label", "unavailable"),
    ("timeout", "unavailable"),
    ("private_citation", "blocked"),
])
def test_only_reviewed_output_is_sent_saved_and_replayed(tmp_path, review_mode, status):
    text = "建议先核对成绩。联系方式 13800138000，另可使用 test@example.com。"
    approved = f"建议先核对成绩。联系方式 {CONTACT_PLACEHOLDER}，另可使用 {CONTACT_PLACEHOLDER}。"
    question = "怎么帮学生规划本学期？"
    requested = []

    async def handle_turn(message, context):
        assert message.message == question
        title = "私有资料 test@example.com" if review_mode == "private_citation" else "成绩查询说明"
        return PublishedTurn(
            status="answered", approved_message=message.message,
            reply=ApprovedReply(
                message_id="reply", text=text,
                citations=[Citation(type="document", title=title, source_ref="school-doc")],
            ),
            session_update=SessionState(subject_ref="student-ref"),
        )

    async def check_citations(owner, citations):
        return True

    async def semantic_review(request):
        requested.append(request.direction)
        if request.direction == "input":
            return await allow_review(request)
        assert request.content == {"text": approved, "citations.0.title": "成绩查询说明"}
        if review_mode == "risk":
            return SemanticResult(
                verdict="risk", reviewed_fields=request.content.keys(), risk_labels={"policy_violation"},
            )
        if review_mode == "insufficient_context":
            return SemanticResult(
                verdict="insufficient_context", reviewed_fields=request.content.keys(), risk_labels=set(),
            )
        if review_mode == "partial":
            return SemanticResult(verdict="allow", reviewed_fields={"text"}, risk_labels=set())
        if review_mode == "invalid_label":
            return {"verdict": "risk", "reviewed_fields": list(request.content), "risk_labels": ["unknown"]}
        if review_mode == "timeout":
            await asyncio.sleep(1)
        return await allow_review(request)

    config = settings(tmp_path, review_timeout_seconds=0.05)
    app = create_app(config, handle_turn=handle_turn, semantic_review=semantic_review, check_citations=check_citations)
    message = {"client_message_id": "output", "message": question}
    with TestClient(app) as client:
        path = create_session(client)
        frames = events(client.post(path, json=message, headers=OWNER))
        assert frames[-1][1]["status"] == status
        assert frames[-1][1] == events(client.post(path, json=message, headers=OWNER))[-1][1]
        history = client.get(path, headers=OWNER).json()["items"][0]
        assert history["message"] == question
        if status == "answered":
            assert "".join(data["text"] for event, data in frames if event == "delta") == approved
            assert history["reply"]["text"] == frames[-1][1]["reply"]["text"] == approved
        else:
            assert [event for event, _ in frames if event not in {"progress", "step"}] == ["accepted", "done"]
            stages = [data["stage"] for event, data in frames if event == "progress"]
            assert stages == ["input_review", "handle_task", "output_review"]
            assert "reply" not in frames[-1][1] and "reply" not in history
    assert requested == (["input"] if review_mode == "private_citation" else ["input", "output"])
    with sqlite3.connect(config.db_path) as db:
        dump = "\n".join(db.iterdump())
        assert "13800138000" not in dump and "test@example.com" not in dump
        assert ("student-ref" in dump) == (status == "answered")


def test_expired_turn_cannot_overwrite_new_session_state(tmp_path):
    store = SQLiteChatStore(tmp_path / "chat.sqlite3")
    store.initialize()
    session_id = store.create_session("teacher")
    expired, _ = store.reserve("teacher", session_id, SendMessage(client_message_id="old", message="old"), 0)
    current, started = store.reserve(
        "teacher", session_id, SendMessage(client_message_id="new", message="new"), 10,
    )
    assert started
    store.finish(current, PublishedTurn(
        status="answered", approved_message="new", reply=ApprovedReply(message_id="new", text="已更新"),
        session_update=SessionState(subject_ref="new"),
    ))
    store.finish(expired, PublishedTurn(
        status="answered", approved_message="old", reply=ApprovedReply(message_id="old", text="旧数据"),
        session_update=SessionState(subject_ref="old"),
    ))
    snapshot = store.snapshot("teacher", session_id)
    assert snapshot.version == 1
    assert snapshot.state.subject_ref == "new"
    assert snapshot.history[0].result.status == "unavailable"
