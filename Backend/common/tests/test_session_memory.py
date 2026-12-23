"""Authenticated chat, real SQLite, isolated data services and the actual SSE response."""
import json
import sqlite3
import time
from unittest.mock import AsyncMock

import httpx
from fastapi.testclient import TestClient

from Backend.changfeng.tests.test_career_harness import CareerFixture, setup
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
from Backend.common.tests.test_memory import ask
from Backend.moderation.review import SemanticResult

SUMMARY = "总结一下这次会话的主要内容。"
PENDING = "刚才我们还有哪些事项没有确认？"
RESTORE = "回到刚才李欣悦的就业问题。"
REWRITE = "把第三轮关于就业建议的答复整理一下。"


def preview(tmp_path, **kwargs):
    return TestClient(create_app(settings(tmp_path), semantic_review=allow_review, **kwargs))


def test_history_rewrite_summary_and_restore_are_separate_and_in_scope(tmp_path):
    model = AsyncMock()
    with preview(tmp_path, conversation_model=model, intent_model=model) as client:
        path = session(client)
        ask(client, path, "查李欣悦的成绩", "1")
        ask(client, path, "谢谢", "2")
        third = ask(client, path, "她的就业情况呢？", "3")
        ask(client, path, "张晨的成绩", "4")
        result = ask(client, path, REWRITE, "edit")
        assert "• " in result["reply"]["text"] and "数据分析" in result["reply"]["text"]
        assert "张晨" not in str(result)
        brief = ask(client, path, "把第三轮的答复改成两句话", "brief")["reply"]["text"]
        assert "数据分析" in brief and brief.count("。") == 2 and "张晨" not in brief
        assert third["reply"]["text"] in ask(client, path, "查看第三轮的答复", "answer")["reply"]["text"]
        assert "她的就业情况呢" in ask(client, path, "我第三轮问了什么", "q")["reply"]["text"]
        wrong = ask(client, path, "把第三轮关于学业的答复整理一下", "wrong")
        assert wrong["status"] == "needs_info" and "数据分析" not in str(wrong)
        subjects = ask(client, path, "我们刚才讨论过哪些学生？", "subjects")["reply"]["text"]
        assert "李欣悦" in subjects and "张晨（2 位" in subjects
        summary = ask(client, path, SUMMARY, "summary")
        assert all(word in summary["reply"]["text"] for word in ("李欣悦", "学业情况", "就业建议", "张晨"))
        assert all(word not in str(summary) for word in ("谢谢", "preview-", "task_key", "source_id", "答复整理"))
        assert ask(client, path, SUMMARY, "summary") == summary
        restored = ask(client, path, RESTORE, "restore")
        assert "数据分析" in restored["reply"]["text"] and "张晨" not in str(restored)
        assert "李欣悦" in ask(client, path, "她会不会延毕？", "again")["reply"]["text"]
        assert client.get(path, headers=LIMITED).status_code == 404
        other = session(client)
        assert ask(client, other, RESTORE, "new")["status"] == "needs_info"
        assert "数据分析" not in str(ask(client, other, REWRITE, "unknown"))
        model.assert_not_called()


def test_ambiguous_or_unmatched_restore_is_a_boundary_not_a_fallback(tmp_path):
    with preview(tmp_path) as client:
        path = session(client)
        ask(client, path, "张晨的学业情况", "a")
        ask(client, path, "李欣悦的成绩", "b")
        result = ask(client, path, "回到张晨的学业问题", "c")
        assert result["status"] == "needs_info" and "李欣悦" not in str(result)
        assert ask(client, path, "她的就业情况呢", "d")["status"] == "needs_info"
        assert ask(client, path, "回到第二轮", "e")["status"] == "answered"
        assert ask(client, path, "回到韩一帆的就业问题", "f")["status"] == "needs_info"
        assert ask(client, path, "她会不会延毕", "g")["status"] == "needs_info"


def test_name_then_topic_closes_the_choice_and_supports_later_restoration(tmp_path):
    with preview(tmp_path) as client:
        path = session(client)
        assert ask(client, path, "那李欣悦呢？", "one")["missing_fields"] == ["intent"]
        ask(client, path, "学业情况", "two")
        ask(client, path, "她的就业情况呢？", "three")
        assert "没有" in ask(client, path, PENDING, "done")["reply"]["text"]
        assert "数据分析" in ask(client, path, RESTORE, "restore")["reply"]["text"]


def test_summary_budget_does_not_limit_exact_round_or_student_lookup(tmp_path):
    with preview(tmp_path) as client:
        path = session(client)
        ask(client, path, "李欣悦的就业情况呢？", "first")
        for i in range(50):
            ask(client, path, "你有什么功能？", str(i))
        recap = ask(client, path, SUMMARY, "summary")
        body = recap["reply"]["text"]
        assert len(body) <= 3000 and "最近的部分" in body
        assert "李欣悦" not in body
        assert "数据分析" in ask(client, path, "查看第一轮的答复", "exact")["reply"]["text"]
        assert "数据分析" in ask(client, path, RESTORE, "restore")["reply"]["text"]
        with sqlite3.connect(tmp_path / "chat.sqlite3") as db:
            assert db.execute("SELECT count(*) FROM chat_memory_source WHERE recap_id=?",
                              (recap["request_id"],)).fetchone()[0] == 48


def test_pre_index_turns_can_be_quoted_but_never_reconstructed_as_commands(tmp_path):
    with preview(tmp_path) as client:
        path = session(client)
        ask(client, path, "李欣悦的学业情况", "old")
    with sqlite3.connect(tmp_path / "chat.sqlite3") as db:
        db.executescript("DROP TABLE chat_task_subject; DROP TABLE chat_task; DROP TABLE chat_memory_summary;")
    with preview(tmp_path) as client:
        assert "157" in ask(client, path, "查看第一轮答复", "read")["reply"]["text"]
        assert ask(client, path, "回到第一轮", "restore")["status"] == "needs_info"
        ask(client, path, "李欣悦的就业情况", "new")
        assert "数据分析" in ask(client, path, RESTORE, "active")["reply"]["text"]


def test_task_dependencies_refer_to_the_correct_published_tasks(tmp_path):
    with preview(tmp_path) as client:
        path = session(client)
        result = ask(client, path, "先查李欣悦的毕业要求，再看看她会不会延毕", "a")
        assert result["status"] == "answered"
        with sqlite3.connect(tmp_path / "chat.sqlite3") as db:
            first, second = [json.loads(row[0]) for row in db.execute("SELECT digest FROM chat_task ORDER BY rowid")]
            assert second["dependencies"] == [first["key"]]
            assert first["subjects"] == second["subjects"]
        assert ask(client, path, "回到第一轮", "b")["status"] == "needs_info"


def test_thirty_turns_restart_and_recovery_uses_new_data_not_a_replayed_answer(tmp_path):
    source = AcademicService()
    source.visible = {"S001"}
    score = 81.5

    async def service(req):
        res = await source(req)
        if req.url.path.endswith("/overview"):
            return httpx.Response(200, json=dict(res.json(), average_score=score))
        return res

    with TestClient(app_for(tmp_path, service)) as client:
        path = session(client)
        ask(client, path, "张晨上学期的平均分", "1")
        for i in range(2, 31):
            ask(client, path, "你有什么功能？" if i % 3 == 0 else "谢谢", str(i))
        assert source.terms == ["previous"]
    score = 94.25
    with TestClient(app_for(tmp_path, service)) as client:
        path_summary = ask(client, path, SUMMARY, "summary")["reply"]["text"]
        assert "81.5" in path_summary and "94.25" not in path_summary
        before = ask(client, path, "查看第一轮的答复", "before")
        assert "81.5" in before["reply"]["text"] and source.terms == ["previous"]
        fresh = ask(client, path, "回到张晨的学业问题", "fresh")
        assert "94.25" in fresh["reply"]["text"] and "81.5" not in str(fresh)
        assert "学分" not in fresh["reply"]["text"] and source.terms == ["previous", "previous"]
        assert ask(client, path, "回到张晨的学业问题", "fresh") == fresh
        ask(client, path, "那本学期呢？", "new-period")
        assert source.terms == ["previous", "previous", "current"]
        missing = ask(client, path, "回到张晨的上学期绩点问题", "missing")
        assert missing["status"] == "needs_info" and "94.25" not in str(missing)
        ask(client, path, "回到张晨上学期的平均分问题", "exact-period")
        assert source.terms == ["previous", "previous", "current", "previous"]
    with sqlite3.connect(tmp_path / "chat.sqlite3") as db:
        assert db.execute("SELECT DISTINCT segment FROM chat_memory_summary ORDER BY segment").fetchall() == [
            (i,) for i in range(6)
        ]
        assert db.execute("SELECT count(*) FROM chat_task WHERE intent='academic_review'").fetchone()[0] == 4


def test_pending_across_topics_resume_cancel_and_correction(tmp_path):
    with preview(tmp_path) as client:
        path = session(client)
        ask(client, path, "查她的成绩", "pending")
        assert "学生姓名" in ask(client, path, PENDING, "check")["reply"]["text"]
        ask(client, path, "你有哪些功能？", "help")
        assert ask(client, path, "回到第一轮", "back")["missing_fields"] == ["student_name"]
        ask(client, path, "李欣悦", "supplied")
        assert "没有" in ask(client, path, PENDING, "done")["reply"]["text"]
        ask(client, path, "我刚才说错了，是上学期", "fix")
        assert "上学期" in ask(client, path, PENDING, "partial")["reply"]["text"]
        assert "已被后续条件替代" in ask(client, path, "查看本次会话的任务历史", "tasks")["reply"]["text"]
        assert ask(client, path, "回到第五轮", "old")["status"] == "needs_info"
        ask(client, path, "她的就业情况呢", "wait")
        ask(client, path, "不用查了", "stop")
        assert "就业" not in ask(client, path, PENDING, "cancelled")["reply"]["text"]
    with sqlite3.connect(tmp_path / "chat.sqlite3") as db:
        rows = db.execute("SELECT task_key, status FROM chat_task WHERE intent='academic_review' ORDER BY rowid").fetchall()
        assert len({r[0] for r in rows[:3]}) == 1 and rows[3][0] != rows[0][0]
        assert [r[1] for r in rows] == ["superseded", "superseded", "superseded", "partial"]


def test_career_references_and_no_historical_requery_for_rewrite(tmp_path):
    source = CareerFixture()
    source.visible = {"S001"}
    with setup(tmp_path, source) as client:
        path = session(client)
        ask(client, path, "你好", "1")
        ask(client, path, "谢谢", "2")
        response = ask(client, path, "给张晨一些就业建议", "3")
        citations = response["reply"]["citations"]
        assert "Java" in ask(client, path, REWRITE, "4")["reply"]["text"]
        assert "就业建议" in ask(client, path, SUMMARY, "5")["reply"]["text"]
        assert source.calls == ["S001"]
        assert "Java" in ask(client, path, "回到张晨的就业问题", "6")["reply"]["text"]
        assert source.calls == ["S001", "S001"]
        with sqlite3.connect(tmp_path / "chat.sqlite3") as db:
            payload, resume = db.execute("SELECT digest, resume FROM chat_task WHERE source_id=?",
                                         (response["request_id"],)).fetchone()
            facts = json.loads(payload)["evidence"]
            assert {f["kind"] for f in facts} >= {"user_statement", "agent_analysis", "verified_fact"}
            assert [f["version"] for f in facts if "citation" in f] == [c["version"] for c in citations]
            assert all(s not in payload + resume for s in ("Java", "样例企业", "比较案例"))
        source.visible.clear()
        assert ask(client, path, REWRITE, "4")["status"] == "denied"
        assert ask(client, path, SUMMARY, "5")["status"] == "denied"
        assert "Java" not in client.get(path, headers=OWNER).text


def test_summary_review_failure_no_commit_and_authorization_change_before_delivery(tmp_path):
    source = AcademicService()
    source.visible = {"S001"}
    calls = []
    revoke = False

    async def review(req):
        calls.append(req.direction)
        if req.direction == "output" and "会话摘要" in req.content["text"]:
            if not revoke:
                return SemanticResult(verdict="risk", reviewed_fields=req.content.keys(), risk_labels={"policy_violation"})
            source.visible.clear()
        return await allow_review(req)

    with TestClient(app_for(tmp_path, source, review)) as client:
        path = session(client)
        ask(client, path, "张晨的平均分", "1")
        calls.clear()
        assert ask(client, path, SUMMARY, "2")["status"] == "blocked"
        assert calls == ["input", "output"]
        revoke = True
        frames = send(client, path, SUMMARY, "3")
        assert frames[-1][1]["status"] == "denied"
        assert not any(event == "delta" for event, _ in frames)
        assert "张晨" not in str(frames)
        with sqlite3.connect(tmp_path / "chat.sqlite3") as db:
            for table in ("chat_task", "chat_task_subject", "chat_memory_summary", "chat_memory_source"):
                assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_transient_outage_then_expiry_clears_index_and_derived_content(tmp_path):
    source = AcademicService()
    source.visible = {"S001"}
    outage = False

    async def service(req):
        if outage and req.url.path.endswith("/visibility"):
            raise httpx.ReadTimeout("temporary")
        return await source(req)

    with TestClient(app_for(tmp_path, service)) as client:
        path = session(client)
        original = ask(client, path, "张晨的平均分", "first")
        recap = ask(client, path, SUMMARY, "s")
        outage = True
        assert ask(client, path, SUMMARY, "s")["status"] == "unavailable"
        assert ask(client, path, "回到第一轮", "out")["status"] == "unavailable"
        outage = False
        assert ask(client, path, SUMMARY, "s") == recap
        store = SQLiteChatStore(tmp_path / "chat.sqlite3", retention_seconds=120)
        with store.connection() as db:
            db.execute("UPDATE chat_turn SET published_at=? WHERE request_id=?",
                       (time.time()-300, original["request_id"]))
        store.purge_expired()
        assert ask(client, path, SUMMARY, "s")["status"] == "denied"
        assert ask(client, path, "查看第1轮答复", "x")["status"] == "denied"
        assert ask(client, path, "回到张晨的学业问题", "none")["status"] == "needs_info"
        assert source.terms == ["latest"]
        with store.connection() as db:
            for table in ("chat_task", "chat_task_subject", "chat_memory_summary", "chat_memory_source"):
                assert not db.execute(f"SELECT * FROM {table}").fetchall()
