"""Exercise the V2 contract at the public chat boundary with isolated identity and directory."""
import json
import sqlite3
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from Backend.changfeng.tests.test_chat import allow_review, events
from Backend.common.tests.test_identity import change, login, profile_app, send, session
from Backend.common.tests.test_identity import config as config  # noqa: PLC0414 -- shared pytest fixture
from Backend.intent.models import Candidate, ModelResult
from Backend.moderation.review import SemanticResult

CHOOSE = "我想看看我负责的学生信息"
CONFIRM = "我想看看我负责的学生资料"
FIRST = "202210700001"
OUTSIDE = "202210700099"


def state(config):
    with sqlite3.connect(config.db_path) as db:
        return json.loads(db.execute("SELECT state_json FROM chat_session ORDER BY rowid DESC LIMIT 1").fetchone()[0])


def test_only_a_reviewed_question_survives_restart_and_resolves_once(config):
    change(config, student_scope=[FIRST], permissions=[])
    model = AsyncMock()
    app, _, directory = profile_app(config, model=model)
    directory.visible = {FIRST, OUTSIDE}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        prompt = send(client, path, headers, CHOOSE, "first")
        assert prompt["status"] == "needs_info" and "query_fields" in prompt["missing_fields"]
        before = state(config)["intent_snapshot"]
        assert before["pending_clarification"]["kind"] == "single_choice"
        assert before["pending_clarification"]["scope"] == "my_students"
        assert not directory.calls and FIRST not in str(before)
        assert send(client, path, headers, "是的", "repeat")["status"] == "needs_info"
        assert state(config)["intent_snapshot"] == before
        assert not directory.calls
    app, _, directory = profile_app(config, model=model)
    directory.visible = {FIRST, OUTSIDE}
    with TestClient(app) as client:
        headers = login(client)
        frames = events(client.post(path, headers=headers, json={"message": "第二个", "client_message_id": "selected"}))
        result = frames[-1][1]
        assert result["status"] == "answered" and FIRST in result["reply"]["text"]
        assert "".join(d["text"] for e, d in frames if e == "delta") == result["reply"]["text"]
        assert OUTSIDE not in str(frames) and "contacts" not in directory.calls
        assert send(client, path, headers, "第二个", "selected") == result
        history = client.get(path, headers=headers).json()
        assert "pending_clarification" not in str(history) and before["pending_choice_id"] not in str(history)
        assert not state(config)["intent_snapshot"]["pending_clarification"]
        with sqlite3.connect(config.db_path) as db:
            rows = db.execute("SELECT task_key,status FROM chat_task ORDER BY rowid").fetchall()
            assert rows == [(before["pending_choice_id"], "superseded"), (before["pending_choice_id"], "completed")]
            assert all(FIRST not in r[0] for r in db.execute("SELECT digest FROM chat_task"))
        model.assert_not_awaited()


@pytest.mark.parametrize("stop", ["risk", "error"])
def test_failed_output_review_never_commits_a_proposal(config, stop):
    calls = []

    async def gate(request):
        calls.append(request.direction)
        if request.direction == "output" and len(calls) == 2:
            assert CHOOSE in request.approved_question
            if stop == "error":
                raise TimeoutError
            return SemanticResult(verdict="risk", risk_labels={"personal_data"}, reviewed_fields=request.content.keys())
        return await allow_review(request)

    model = AsyncMock(return_value=ModelResult(status="matched", tasks=[Candidate(intent="unclear")]))
    app, _, directory = profile_app(config, model=model, review=gate)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        result = send(client, path, headers, CHOOSE, "p")
        assert result["status"] == ("blocked" if stop == "risk" else "unavailable")
        assert calls == ["input", "output"] and not state(config).get("intent_snapshot")
        send(client, path, headers, "第二个", "a")
        assert not directory.calls and "semantic" not in model.await_args.args[1]


def test_verified_group_uses_only_the_original_members_and_rechecks_revocation(config):
    change(config, student_scope=[FIRST, OUTSIDE], permissions=[])
    text = "那他们对应的编号也给我一下"
    model = AsyncMock(return_value=ModelResult.model_validate({"status": "matched", "tasks": [{
        "intent": "student_lookup", "query": {"operation": "list", "scope": "previous_group",
                                              "requested_fields": ["student_id"], "evidence": text},
    }]}))
    app, _, directory = profile_app(config, model=model)
    directory.visible = {FIRST}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        assert send(client, path, headers, CONFIRM, "p")["status"] == "needs_info"
        assert not directory.calls
        assert send(client, path, headers, "对", "ok")["status"] == "answered"
        directory.visible.add(OUTSIDE)
        result = send(client, path, headers, text, "ids")
        assert result["status"] == "answered" and FIRST in str(result) and OUTSIDE not in str(result)
        model.assert_awaited_once()
        context = model.await_args.args[1]
        assert context["semantic"]["has_verified_previous_group"]
        assert context["semantic"]["previous_fields"] == ["student_name", "class_name"]
        assert all(v not in str(context) for v in (FIRST, OUTSIDE, "学生甲", "pc:", "preview_teacher", "server-turn"))
        directory.visible.remove(FIRST)
        again = send(client, path, headers, text, "revoked")
        assert again["status"] == "needs_info" and OUTSIDE not in str(again) and FIRST not in str(again)
        assert FIRST not in client.get(path, headers=headers).text
        model.assert_awaited_once()


def test_pending_state_expires_cancels_and_never_crosses_session(config):
    model = AsyncMock(return_value=ModelResult(status="matched", tasks=[Candidate(intent="unclear")]))
    app, _, directory = profile_app(config, model=model)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        send(client, path, headers, CHOOSE, "prompt")
        send(client, session(client, headers), headers, "第二个", "other")
        assert "semantic" not in model.await_args.args[1]
        for n in range(6):
            assert send(client, path, headers, "是的", str(n))["status"] == "needs_info"
        send(client, path, headers, "第二个", "expired")
        assert "semantic" not in model.await_args.args[1]
        send(client, path, headers, CONFIRM, "new")
        send(client, path, headers, "算了，不查了", "cancel")
        send(client, path, headers, "是的", "late")
        assert "semantic" not in model.await_args.args[1] and not directory.calls
        with sqlite3.connect(config.db_path) as db:
            assert db.execute("SELECT count(*) FROM chat_task WHERE status='cancelled'").fetchone()[0] >= 1
