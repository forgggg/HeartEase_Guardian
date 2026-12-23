"""Exercise memory via the authenticated HTTP pipeline and the real SQLite store."""
import json
import sqlite3
import time
from unittest.mock import AsyncMock

import httpx
from fastapi.testclient import TestClient

from Backend.changfeng.tests.test_harness import AcademicService
from Backend.changfeng.tests.test_intent_preview import (
    LIMITED,
    OWNER,
    allow_review,
    settings,
)
from Backend.changfeng.tests.test_security_lifecycle import app_for, send, session
from Backend.common.main import create_app
from Backend.common.store import SQLiteChatStore
from Backend.moderation.review import SemanticResult

RECALL = "我之前都问了你哪些问题"


def ask(client, path, text, key):
    frames = send(client, path, text, key)
    result = frames[-1][1]
    if "reply" in result:
        assert "".join(data["text"] for event, data in frames if event == "delta") == result["reply"]["text"]
    return result


def test_exact_question_and_review_only_no_model_or_extra_business_query(tmp_path):
    calls = []

    async def check(request):
        calls.append(request.direction)
        return await allow_review(request)

    generate, classify = AsyncMock(), AsyncMock()
    config = settings(tmp_path)
    with TestClient(create_app(config, semantic_review=check, conversation_model=generate, intent_model=classify)) as client:
        path = session(client)
        questions = ["李欣悦的学业情况怎么样？", "她的就业情况呢？"]
        for index, text in enumerate(questions):
            ask(client, path, text, f"q{index}")
        ask(client, path, "谢谢", "thanks")
        calls.clear()
        recall = ask(client, path, RECALL, "list")
        assert calls == ["input", "output"]
        assert recall["status"] == "answered"
        text = recall["reply"]["text"]
        assert all(question in text for question in questions)
        assert all(word not in text for word in ["谢谢", RECALL, "样例", "157", "preview-"])
        assert ask(client, path, RECALL, "list") == recall
        assert calls == ["input", "output"]
        assert questions[0] in ask(client, path, "我第一个问题是什么？", "first")["reply"]["text"]
        assert questions[1] in ask(client, path, "上一个问题是什么？", "last")["reply"]["text"]
        answer = ask(client, path, "我之前有问过就业相关的问题吗？", "topic")["reply"]["text"]
        assert questions[1] in answer and questions[0] not in answer
        assert client.get(path, headers=LIMITED).status_code == 404
        assert "没有" in ask(client, session(client), RECALL, "new")["reply"]["text"]
        classify.assert_not_called()
        generate.assert_not_called()


def test_visible_prior_turn_survives_thanks_recap_restart_and_period_change(tmp_path):
    source = AcademicService()
    source.visible = {"S001"}
    with TestClient(app_for(tmp_path, source)) as client:
        path = session(client)
        ask(client, path, "张晨本学期的平均成绩是多少？", "1")
        ask(client, path, "谢谢你", "2")
        ask(client, path, RECALL, "3")
        assert source.terms == ["current"]
    with TestClient(app_for(tmp_path, source)) as client:
        previous = ask(client, path, "那上学期呢？", "4")
        assert source.terms == ["current", "previous"]
        assert "86.25" in previous["reply"]["text"] and "学分" not in previous["reply"]["text"]
        metric = ask(client, path, "那绩点呢？", "5")
        assert source.terms[-1] == "previous" and "没有绩点" in metric["reply"]["text"]
        assert "86.25" not in metric["reply"]["text"]
        assert ask(client, session(client), "那上学期呢？", "empty")["status"] == "needs_info"


def test_window_does_not_search_past_a_barrier_and_history_is_independent(tmp_path):
    with TestClient(create_app(settings(tmp_path), semantic_review=allow_review)) as client:
        path = session(client)
        first = "李欣悦这学期的成绩"
        ask(client, path, first, "1")
        for i in range(6):
            ask(client, path, "谢谢", str(i+2))
        assert first in ask(client, path, RECALL, "list")["reply"]["text"]
        assert ask(client, path, "她会不会延毕？", "no")["status"] == "needs_info"
        ask(client, path, "谢谢", "thanks")
        pending = ask(client, path, "李欣悦", "name")
        assert "延毕风险" in pending["reply"]["text"]
        switched = ask(client, path, "那张晨呢？", "next")
        assert "李欣悦" not in switched["reply"]["text"] and "计科 2 班" in switched["reply"]["text"]
        assert ask(client, path, "她的就业情况呢？", "ambiguous")["status"] == "needs_info"


def test_recap_and_short_term_source_revoked_after_thanks(tmp_path):
    source = AcademicService()
    source.visible = {"S001"}
    with TestClient(app_for(tmp_path, source)) as client:
        path = session(client)
        ask(client, path, "张晨的成绩", "1")
        assert "张晨" in ask(client, path, RECALL, "2")["reply"]["text"]
        ask(client, path, "谢谢", "3")
        source.visible.clear()
        assert ask(client, path, "那上学期呢", "new")["status"] == "needs_info"
        assert ask(client, path, RECALL, "2")["status"] == "denied"
        source.visible.add("S001")
        assert "张晨" not in client.get(path, headers=OWNER).text
        assert source.overview_calls == ["S001"]
        with sqlite3.connect(tmp_path / "chat.sqlite3") as db:
            assert not db.execute("SELECT * FROM chat_memory_source").fetchall()
            assert "张晨" not in str(db.execute("SELECT result_json FROM chat_turn").fetchall())


def test_temporary_outage_and_expiry_do_not_resurrect_recaps(tmp_path):
    source = AcademicService()
    source.visible = {"S001"}
    outage = False

    async def transport(request):
        if outage and request.url.path.endswith("/visibility"):
            raise httpx.ReadTimeout("temporary")
        return await source(request)

    with TestClient(app_for(tmp_path, transport)) as client:
        path = session(client)
        original = ask(client, path, "张晨的平均分", "data")
        recap = ask(client, path, RECALL, "recap")
        assert "张晨" in recap["reply"]["text"]
        outage = True
        assert ask(client, path, RECALL, "recap")["status"] == "unavailable"
        assert ask(client, path, RECALL, "again")["status"] == "unavailable"
        outage = False
        assert ask(client, path, RECALL, "recap") == recap
        store = SQLiteChatStore(tmp_path / "chat.sqlite3", retention_seconds=120)
        with store.connection() as db:
            db.execute("UPDATE chat_turn SET published_at=? WHERE request_id=?",
                       (time.time()-240, original["request_id"]))
        store.purge_expired()
        assert ask(client, path, RECALL, "recap")["status"] == "denied"
        assert "张晨" not in client.get(path, headers=OWNER).text


def test_review_rejection_cannot_create_history_or_memory_links(tmp_path):
    async def review(request):
        if request.direction == "output" and ("可查看的提问" in request.content["text"] or "延毕" in request.content["text"]):
            return SemanticResult(verdict="risk", reviewed_fields=request.content.keys(), risk_labels={"policy_violation"})
        return await allow_review(request)

    with TestClient(create_app(settings(tmp_path), semantic_review=review)) as client:
        path = session(client)
        ask(client, path, "李欣悦的成绩", "1")
        assert ask(client, path, "她会不会延毕？", "2")["status"] == "blocked"
        result = ask(client, path, RECALL, "3")
        assert result["status"] == "blocked" and "reply" not in result
        with sqlite3.connect(tmp_path / "chat.sqlite3") as db:
            assert not db.execute("SELECT * FROM chat_memory_source").fetchall()
            state = json.loads(db.execute("SELECT state_json FROM chat_session").fetchone()[0])
            assert state["intent_snapshot"]["last_student_task"]["intent"] == "academic_review"


def test_revoking_source_while_reviewing_a_recap_stops_publication(tmp_path):
    source = AcademicService()
    source.visible = {"S001"}
    revoke = False

    async def review(request):
        if revoke and request.direction == "output":
            source.visible.clear()
        return await allow_review(request)

    with TestClient(app_for(tmp_path, source, review)) as client:
        path = session(client)
        ask(client, path, "张晨的成绩", "one")
        revoke = True
        frames = send(client, path, RECALL, "two")
        assert frames[-1][1]["status"] == "denied"
        assert not any(event == "delta" for event, _data in frames)
        assert "张晨" not in str(frames)


def test_window_skips_only_courtesy_and_does_not_reuse_a_different_person(tmp_path):
    with TestClient(create_app(settings(tmp_path), semantic_review=allow_review)) as client:
        path = session(client)
        ask(client, path, "查询李欣悦的成绩", "1")
        ask(client, path, "查询韩一帆的成绩", "2")
        ask(client, path, "谢谢", "3")
        assert ask(client, path, "她的学业情况呢", "4")["status"] == "needs_info"
        assert ask(client, path, "不用查了", "5")["status"] == "needs_info"
        assert ask(client, path, "李欣悦", "6")["missing_fields"] == ["intent"]


def test_sixth_turn_still_resolves_unique_student_and_stores_reference_only(tmp_path):
    with TestClient(create_app(settings(tmp_path), semantic_review=allow_review)) as client:
        path = session(client)
        ask(client, path, "李欣悦的学业情况怎么样", "one")
        for i in range(5):
            ask(client, path, "谢谢", f"thanks{i}")
        assert "李欣悦" in ask(client, path, "她会不会延毕？", "risk")["reply"]["text"]
        state = SQLiteChatStore(tmp_path / "chat.sqlite3").snapshot("preview_teacher", path.split("/")[-2], 6)
        assert len(state.history) == 6 and state.state.intent_snapshot.source_turn_id == state.history[-1].request_id
        assert state.state.intent_snapshot.last_student_task.intent == "academic_risk"
        assert "李欣悦" not in state.state.model_dump_json()


def test_period_change_while_waiting_for_student_keeps_question_pending(tmp_path):
    source = AcademicService()
    source.visible = {"S001"}
    with TestClient(app_for(tmp_path, source)) as client:
        path = session(client)
        assert ask(client, path, "查本学期的平均分", "1")["missing_fields"] == ["student_name"]
        assert ask(client, path, "那上学期呢？", "2")["missing_fields"] == ["student_name"]
        assert not source.overview_calls
        answer = ask(client, path, "张晨", "3")["reply"]["text"]
        assert source.terms == ["previous"] and "86.25" in answer and "学分" not in answer


def test_temporary_recheck_failure_does_not_ask_for_a_missing_name(tmp_path):
    source = AcademicService()
    source.visible = {"S001"}
    outage = False

    async def transport(request):
        if outage and request.url.path.endswith("/visibility"):
            raise httpx.ReadTimeout("temporary")
        return await source(request)

    with TestClient(app_for(tmp_path, transport)) as client:
        for follow_up in ("那上学期呢？", "她的就业情况呢？"):
            path = session(client)
            outage = False
            assert ask(client, path, "张晨本学期的平均分", "1")["status"] == "answered"
            outage = True
            failed = ask(client, path, follow_up, "2")
            assert failed["status"] == "unavailable" and "张晨" not in str(failed)
        assert source.terms == ["current", "current"]
