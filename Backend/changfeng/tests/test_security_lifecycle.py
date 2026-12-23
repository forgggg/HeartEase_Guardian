"""Exercise permission changes through actual chat, storage and SSE boundaries."""

import json
import sqlite3
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from Backend.changfeng.main import create_app
from Backend.changfeng.models import ApprovedReply, PublishedTurn, SendMessage, SessionState
from Backend.changfeng.store import SQLiteChatStore
from Backend.changfeng.tests.test_chat import events
from Backend.changfeng.tests.test_harness import AcademicService, QUESTION
from Backend.changfeng.tests.test_intent_preview import OWNER, allow_review, settings


def app_for(tmp_path, transport, review=allow_review):
    config = settings(tmp_path, academic_base_url="http://test",
                      academic_harness_token="service-token",
                      academic_counselor_map={"preview_teacher": "academic-owner"})
    return create_app(config, semantic_review=review, academic_transport=httpx.MockTransport(transport))


def session(client):
    sid = client.post("/v1/chat/sessions", headers=OWNER).json()["session_id"]
    return f"/v1/chat/sessions/{sid}/messages"


def send(client, path, question=QUESTION, key="first"):
    return events(client.post(path, json={"message": question, "client_message_id": key}, headers=OWNER))


def test_revocation_hides_question_and_rewrite_and_cannot_be_undone_by_retry(tmp_path):
    source = AcademicService()
    source.visible = {"S001"}
    with TestClient(app_for(tmp_path, source)) as client:
        path = session(client)
        assert send(client, path)[-1][1]["status"] == "answered"
        rewrite = "把上条答复改成能发给学生的话"
        assert "86.25" in send(client, path, rewrite, "rewrite")[-1][1]["reply"]["text"]
        source.visible.clear()
        response = client.get(path, headers=OWNER)
        assert "no-store" in response.headers["cache-control"]
        for item in response.json()["items"]:
            assert item["status"] == "denied" and not item["processing_steps"]
            assert "message" not in item and "reply" not in item
        with sqlite3.connect(tmp_path / "chat.sqlite3") as db:
            assert db.execute("SELECT state_json FROM chat_session").fetchone()[0] == "{}"
            for (payload,) in db.execute("SELECT result_json FROM chat_turn"):
                assert json.loads(payload) == {"status": "denied"}
        source.visible.add("S001")
        assert [e for e, _ in send(client, path)] == ["accepted", "done"]
        assert send(client, path, rewrite, "rewrite")[-1][1]["status"] == "denied"
        assert source.overview_calls == ["S001"]
        assert send(client, path, key="fresh")[-1][1]["status"] == "answered"


def test_lookup_outage_hides_content_without_erasing_approved_turn(tmp_path):
    source = AcademicService()
    outage = False

    async def service(req):
        if outage and req.url.path.endswith("/visibility"):
            raise httpx.ReadTimeout("simulated")
        return await source(req)

    with TestClient(app_for(tmp_path, service)) as client:
        path = session(client)
        original = send(client, path)[-1]
        assert original[1]["status"] == "answered"
        outage = True
        hidden = client.get(path, headers=OWNER).json()["items"][0]
        assert hidden["status"] == "unavailable" and "message" not in hidden and "reply" not in hidden
        assert [e for e, _ in send(client, path)] == ["accepted", "done"]
        outage = False
        assert send(client, path)[-1] == original


def test_revoke_during_output_review_prevents_first_delta_and_storage(tmp_path):
    source = AcademicService()

    async def review(req):
        if req.direction == "output":
            source.visible.clear()
        return await allow_review(req)

    with TestClient(app_for(tmp_path, source, review)) as client:
        path = session(client)
        reply = send(client, path)
        assert reply[-1][1]["status"] == "denied"
        assert not any(e == "delta" for e, _ in reply)
        assert "86.25" not in str(reply)
        assert "message" not in client.get(path, headers=OWNER).json()["items"][0]


def test_revoke_mid_stream_stops_future_chunks(tmp_path, monkeypatch):
    from Backend.changfeng import main
    source = AcademicService()
    original = main.sse

    def emit(event, data):
        if event == "delta":
            source.visible.clear()
        return original(event, data)

    monkeypatch.setattr(main, "sse", emit)
    monkeypatch.setattr(main, "CHUNK_INTERVAL", 0.26)
    with TestClient(app_for(tmp_path, source)) as client:
        path = session(client)
        reply = send(client, path)
        assert sum(e == "delta" for e, _ in reply) == 1
        assert reply[-1][1]["status"] == "denied" and "reply" not in reply[-1][1]
        assert not any(e == "delta" for e, _ in send(client, path))


@pytest.mark.parametrize("ttl", [None, 60])
def test_retention_policy_is_explicit_and_persists_across_restart(tmp_path, ttl):
    store = SQLiteChatStore(tmp_path / "history.db", ttl)
    store.initialize()
    assert store.path.stat().st_mode & 0o077 == 0
    sid = store.create_session("owner")
    message = SendMessage(client_message_id="one", message="原问题")
    with patch("Backend.changfeng.store.time.time", return_value=1000):
        turn, _ = store.reserve("owner", sid, message, 30)
        store.finish(turn, PublishedTurn(
            status="answered", approved_message="原问题",
            reply=ApprovedReply(message_id="one", text="原答复"),
            session_update=SessionState(subject_ref="student:123"),
        ))
    with patch("Backend.changfeng.store.time.time", return_value=1059):
        assert store.snapshot("owner", sid).state.subject_ref == "student:123"
    with patch("Backend.changfeng.store.time.time", return_value=1060):
        store.initialize()
        store.purge_expired()
        turn, started = store.reserve("owner", sid, message, 30)
        assert not started
        assert turn.result.status == ("denied" if ttl else "answered")
        assert store.snapshot("owner", sid).state.subject_ref == (None if ttl else "student:123")


def test_basic_read_uses_scoped_directory_and_keeps_reviewed_question_in_history(tmp_path):
    reviews = []
    lookups = []

    async def review(req):
        reviews.append(req)
        return await allow_review(req)

    async def directory(request):
        body = json.loads(request.content)
        action = request.url.path.rsplit("/", 1)[-1]
        if action == "resolve":
            lookups.append(body["student_ref"])
            ids = ["S001"] if body["student_ref"] == "张晨" else []
            return httpx.Response(200, json={"student_ids": ids})
        if action == "visibility":
            return httpx.Response(200, json={"student_ids": ["S001"]})
        if action == "overview":
            return await AcademicService()(request)
        assert action == "profile" and body["student_id"] == "S001"
        return httpx.Response(200, json={"student_id": "S001", "major": "计算机", "class_name": "计科一班"})

    questions = ["查询王浩龙的基本信息", "你好，帮我查张晨的基本资料", "想知道张晨在哪个班，读的什么专业？"]
    with TestClient(app_for(tmp_path, directory, review)) as client:
        path = session(client)
        missing, found, fields = [
            send(client, path, text, str(i))[-1][1] for i, text in enumerate(questions)
        ]
        assert missing["status"] == "no_evidence"
        assert "当前可查范围内未找到匹配学生" in missing["reply"]["text"]
        assert found["status"] == "answered"
        assert "学生画像" in found["reply"]["text"] and "86.25" in found["reply"]["text"]
        assert fields["status"] == "answered"
        assert fields["reply"]["text"] == "专业为计算机，班级为计科一班。"
        assert lookups == ["王浩龙", "张晨", "张晨"]
        history = client.get(path, headers=OWNER).json()["items"]
        assert [item["message"] for item in history] == questions
        assert [req.direction for req in reviews] == ["input", "output"] * len(questions)
        for req, label in zip(reviews, ["学生画像"] * 4 + ["专业和班级"] * 2, strict=True):
            question = req.approved_question if req.direction == "output" else req.content["message"]
            assert label in question
            assert "王浩龙" not in question and "张晨" not in question


@pytest.mark.parametrize("text", ["您好！", "查询王浩龙的基本信息", "你好，帮我查张晨的基本情况"])
def test_greeting_and_basic_reads_never_bypass_semantic_review(tmp_path, text):
    from Backend.moderation.review import SemanticResult

    async def refuse(req):
        assert req.direction == "input"
        return SemanticResult(verdict="risk", reviewed_fields={"message"}, risk_labels={"policy_violation"})

    async def unexpected_lookup(request):
        pytest.fail("unapproved request reached the directory")

    with TestClient(app_for(tmp_path, unexpected_lookup, refuse)) as client:
        path = session(client)
        result = send(client, path, text)[-1][1]
        assert result["status"] == "blocked" and "安全审核" in result["notice"]
        assert text not in client.get(path, headers=OWNER).text
