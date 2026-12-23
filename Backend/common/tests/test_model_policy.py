"""Verify purpose isolation at model boundaries, with no external requests."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from Backend.changfeng.reply_model import Evidence
from Backend.changfeng.tests.test_chat import OWNER, create_session, events, settings
from Backend.changfeng.tests.test_ollama_runtime import app_settings
from Backend.common.main import create_app
from Backend.common.model_policy import (
    guard_client,
    intent_projection,
    reply_projection,
    review_projection,
)
from Backend.moderation.review import SemanticRequest

URL = "https://campus.test/api/chat"
SENSITIVE = ("13800138000", "fixture@example.org", "202210700001", "61000020000101001X")


def test_semantic_intent_projection_rebuilds_only_literal_context():
    recognize = AsyncMock()
    project = intent_projection(recognize)
    view = {
        "active_topic": "student_lookup", "previous_operation": "list", "previous_scope": "my_students",
        "previous_fields": ["student_name", "class_name"], "task_status": "completed",
        "has_verified_previous_group": True,
    }
    flags = {"has_subject": "private", "has_approved_reply": True, "semantic": view, "history": "private"}
    asyncio.run(project(" ".join(SENSITIVE), flags))
    view["previous_fields"].append("private")
    args = recognize.await_args.args
    assert args[1]["semantic"]["previous_fields"] == ["student_name", "class_name"]
    assert args[1]["has_subject"] is False and args[1]["has_approved_reply"] is True
    assert all(v not in str(args) for v in (*SENSITIVE, "private"))
    for extra in [
        {"subject_ref": "student:private"}, {"student_ids": ["private"]}, {"source_turn_id": "private"},
        {"previous_fields": ["student_id", SENSITIVE[2]]}, {"clarification_options": ["张晨"]},
        {"task_status": "historical text"}, {"has_verified_previous_group": 1},
        {"active_topic": "history_lookup"}, {"pending_fields": ["token"]}, {"previous_scope": "all"},
    ]:
        with pytest.raises(ValueError):
            asyncio.run(project("查一下", {"semantic": extra}))
    recognize.assert_awaited_once()


def test_models_receive_only_projected_fields():
    async def exercise():
        reviewer, intent, reply = AsyncMock(), AsyncMock(), AsyncMock()
        text = "查询学业 " + " ".join(SENSITIVE)
        await review_projection(reviewer)(SemanticRequest(
            "input", {"message": text}, {"message": (), "internal": ("private",)}, "private",
        ))
        assert reviewer.await_args.args[0].approved_question is None
        await review_projection(reviewer)(SemanticRequest(
            "output", {"text": text, "citations.0.quote": text, "missing_fields.0": text}, {}, text,
        ))
        await intent_projection(intent)(text, {
            "has_subject": True, "has_approved_reply": False, "actor": "private", "history": text,
        })
        assert intent.await_args.args[1] == {"has_subject": True, "has_approved_reply": False}
        await reply_projection(reply)(text, (Evidence("t1", "学海", text, (text,), text),))
        for captured in [reviewer, intent, reply]:
            seen = str(captured.await_args_list)
            assert "查询学业" in seen
            assert all(value not in seen for value in (*SENSITIVE, "private"))
        with pytest.raises(ValueError):
            await review_projection(reviewer)(SemanticRequest("output", {"text": text, "student_id": "private"}, {}))
        assert reviewer.await_count == 2

    asyncio.run(exercise())


@pytest.mark.parametrize("purpose", ["review", "intent", "reply"])
def test_transport_rechecks_purpose_model_and_destination_on_every_request(tmp_path, purpose):
    policy = tmp_path / "targets.json"
    reached = []

    def receive(request):
        reached.append(request.url)
        return httpx.Response(200, json={})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
            guard_client(client, policy, purpose)
            target = dict(url=URL, model="approved")
            for raw in [None, "{}", "null", "{", json.dumps({"other": target}),
                        '{"%s":{}, "%s":%s}' % (purpose, purpose, json.dumps(target))]:
                if raw:
                    policy.write_text(raw)
                with pytest.raises(httpx.RequestError):
                    await client.post(URL, json={"model": "approved"})
            policy.write_text(json.dumps({purpose: target}))
            for url in [URL + "?key=1", URL + "/extra", URL.replace("https:", "http:"),
                        URL.replace(".test", ".test:1234"), URL.replace("campus.", "other.")]:
                with pytest.raises(httpx.RequestError):
                    await client.post(url, json={"model": "approved"})
            with pytest.raises(httpx.RequestError):
                await client.post(URL, json={"model": "other"})
            assert not reached
            await client.post(URL, json={"model": "approved"})
            policy.write_text("{}")
            with pytest.raises(httpx.RequestError):
                await client.post(URL, json={"model": "approved"})
            assert reached == [httpx.URL(URL)]

    asyncio.run(exercise())


def test_blocked_warmup_and_review_never_reach_transport_or_business(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://text.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-only")
    outbound = AsyncMock()
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", outbound)
    config = app_settings(tmp_path, 900)
    config.model_policy_file.write_text("{}")
    with TestClient(create_app(config)):
        outbound.assert_not_called()

    business = AsyncMock()
    config = settings(tmp_path, review_provider="ollama", review_ollama_base_url="http://review.test",
                      model_policy_file=tmp_path / "missing.json")
    with TestClient(create_app(config, handle_turn=business)) as client:
        path = create_session(client)
        response = client.post(path, headers=OWNER, json={"client_message_id": "one", "message": "张晨的学习情况如何？"})
        assert events(response)[-1][1]["status"] == "unavailable"
    outbound.assert_not_called()
    business.assert_not_called()


def test_withdrawn_review_target_stops_output_before_delivery(tmp_path, monkeypatch):
    from Backend.common.models import ApprovedReply, PublishedTurn

    policy = tmp_path / "targets.json"
    policy.write_text(json.dumps({"review": {"url": "http://review.test/api/generate", "model": "guard"}}))
    sent = []

    async def respond(client, request):
        sent.append(request.url)
        return httpx.Response(200, request=request, json={
            "model": "guard", "done": True, "done_reason": "stop", "response": "Safety: Safe\nCategories: None",
        })

    async def handle(message, context):
        policy.write_text("{}")
        return PublishedTurn(status="answered", approved_message=message.message,
                             reply=ApprovedReply(message_id="test", text="未经审核的答复"))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    config = settings(tmp_path, review_provider="ollama", review_ollama_base_url="http://review.test",
                      review_ollama_model="guard", model_policy_file=policy)
    with TestClient(create_app(config, handle_turn=handle)) as client:
        path = create_session(client)
        response = client.post(path, headers=OWNER, json={"client_message_id": "one", "message": "怎么查毕业要求？"})
        frames = events(response)
        assert len(sent) == 1 and frames[-1][1]["status"] == "unavailable"
        assert all(kind != "delta" for kind, _ in frames)
        assert "未经审核的答复" not in client.get(path, headers=OWNER).text
