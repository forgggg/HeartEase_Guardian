"""Chat API regression for single dispatch, projected delivery, replays and safe fallback."""
import json
import sqlite3
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from Backend.changfeng.tests.test_chat import events
from Backend.common.tests.test_identity import change, login, profile_app, send, session
from Backend.common.tests.test_identity import config as config  # noqa: PLC0414 -- shared pytest fixture
from Backend.intent.models import Candidate, ModelResult, QueryProposal, SessionProposal

FIRST = "202210700001"
OTHER = "202210700099"


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_configuration_selects_one_plan_and_delivery_never_widens_fields(config, version):
    config.intent_routing_version = version
    change(config, student_scope=[FIRST], permissions=[])
    text = "我照看的那拨学员能报一下名字吗"
    model = AsyncMock(return_value=ModelResult(status="matched", tasks=[Candidate(
        intent="student_lookup", query=QueryProposal(
            operation="list", scope="my_students", requested_fields=["student_name"], evidence=text,
        ),
    )]))
    app, _, directory = profile_app(config, model=model)
    directory.visible = {FIRST, OTHER}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        frames = events(client.post(path, headers=headers, json={"message": text, "client_message_id": "test"}))
        result = frames[-1][1]
        model.assert_awaited_once()
        if version == "v1":
            assert result["status"] == "needs_info" and not directory.calls
            return
        assert result["status"] == "answered"
        body = result["reply"]["text"]
        assert "".join(v["text"] for e, v in frames if e == "delta") == body
        assert "学生乙" in body and "班级" not in body and FIRST not in body
        assert directory.calls.count("roster") == 1 and "contacts" not in directory.calls
        with sqlite3.connect(config.db_path) as connection:
            stored, = connection.execute("SELECT result_json FROM chat_turn").fetchone()
            assert "学生乙" not in stored and FIRST not in json.loads(stored)["reply"]["text"]
        assert send(client, path, headers, text, "test") == result
        ids = send(client, path, headers, "他们的学号", "follow")
        assert ids["status"] == "answered" and FIRST in str(ids) and OTHER not in str(ids)
        history = send(client, path, headers, "我之前都问了哪些问题", "history")["reply"]["text"]
        assert "所带学生名单" in history and text not in history and "学生乙" not in history
        model.assert_awaited_once()
        directory.visible.remove(FIRST)
        assert FIRST not in client.get(path, headers=headers).text


def test_suggested_questions_only_read_current_authorized_history(config):
    change(config, student_scope=[FIRST], permissions=[])
    q = "我前面跟你打听过啥"
    model = AsyncMock(return_value=ModelResult(status="session", session=SessionProposal(
        operation="questions", evidence=q,
    )))
    app, _, directory = profile_app(config, model=model)
    directory.visible = {FIRST}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        send(client, path, headers, "我都带哪些学生", "first")
        recalled = send(client, path, headers, q, "second")
        assert recalled["status"] == "answered" and "学生名单" in str(recalled)
        assert "学生乙" not in str(recalled) and FIRST not in str(recalled)
        isolated = send(client, session(client, headers), headers, q, "other")
        assert "学生名单" not in str(isolated)
        assert model.await_count == 2
        assert all(FIRST not in str(call) and "学生乙" not in str(call) for call in model.await_args_list)
        directory.visible.remove(FIRST)
        assert "学生名单" not in str(send(client, path, headers, q, "after"))


def test_timeout_executes_the_verified_part_once(config):
    change(config, student_scope=["S001"], permissions=[])
    model = AsyncMock(side_effect=TimeoutError)
    app, academic, _ = profile_app(config, model=model)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        text = "张晨的成绩和今后适合去什么行业"
        result = send(client, path, headers, text, "one")
        assert result["status"] == "partial"
        assert "稍后重试" in result["reply"]["text"]
        assert send(client, path, headers, text, "one") == result
        model.assert_awaited_once()
        assert academic.overview_calls == ["S001"]


def test_directory_failure_never_publishes_summary_even_on_replay(config, monkeypatch):
    from Backend.changfeng.harness import CareerService, ServiceUnavailable

    change(config, student_scope=[FIRST], permissions=[])
    app, _, directory = profile_app(config)
    directory.visible = {FIRST}
    real = CareerService.roster
    failure = AsyncMock(side_effect=ServiceUnavailable)
    monkeypatch.setattr(CareerService, "roster", failure)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        payload = {"message": "我都带哪些学生", "client_message_id": "unavailable"}

        def replay():
            frames = events(client.post(path, headers=headers, json=payload))
            assert frames[-1][0] == "done"
            result = frames[-1][1]
            assert "".join(v["text"] for e, v in frames if e == "delta") == result.get("reply", {}).get("text", "")
            return result

        for _ in range(2):
            result = replay()
            assert result["status"] == "unavailable" and "reply" not in result
        assert failure.await_count == 2
        assert client.get(path, headers=headers).json()["items"][0]["status"] == "unavailable"
        monkeypatch.setattr(CareerService, "roster", real)
        assert "学生乙" in replay()["reply"]["text"]
        directory.visible.clear()
        assert "学生乙" not in str(replay())


def test_overbroad_model_list_is_stopped_before_directory_access(config):
    change(config, student_scope=[FIRST], permissions=[])
    text = "只列出我管的学生中当过班长的那些人"
    model = AsyncMock(return_value=ModelResult(status="matched", tasks=[Candidate(
        intent="student_lookup", query=QueryProposal(operation="list", scope="my_students",
                                                     requested_fields=["student_name", "class_name"], evidence=text)
    )]))
    app, _, directory = profile_app(config, model=model)
    directory.visible = {FIRST}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        result = send(client, path, headers, text, "filtered")
        assert result["status"] == "needs_info"
        assert not directory.calls and FIRST not in str(result)


def contact_model():
    async def predict(text, context):
        return ModelResult(status="matched", tasks=[Candidate(
            intent="student_lookup", query=QueryProposal(
                operation="list", scope="previous_group", requested_fields=["email"], evidence=text,
            ),
        )])
    return AsyncMock(side_effect=predict)


@pytest.mark.parametrize("provider", ["local", "rules-only"])
def test_v2_contact_projection_rechecks_exact_batch_on_delivery_history_and_replay(config, provider):
    config.review_provider = provider
    from Backend.changfeng.tests.test_profile_display import MASKED_EMAIL, MASKED_PHONE, EMAIL, PHONE

    change(config, student_scope=[FIRST, OTHER], permissions=["contact.read"])
    model = contact_model()
    app, _, directory = profile_app(config, model=model)
    directory.visible = {FIRST}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        assert send(client, path, headers, "我都带哪些学生", "one")["status"] == "answered"
        assert MASKED_PHONE in str(send(client, path, headers, "给我他们的联系电话", "two"))
        directory.visible.add(OTHER)
        payload = {"message": "那他们的邮箱呢", "client_message_id": "three"}
        stream = events(client.post(path, headers=headers, json=payload))
        answer = stream[-1][1]
        body = answer["reply"]["text"]
        assert answer["status"] == "answered" and body.count(MASKED_EMAIL) == 1
        assert "".join(data["text"] for key, data in stream if key == "delta") == body
        assert all(value not in body for value in (PHONE, EMAIL, MASKED_PHONE, FIRST, OTHER))
        assert directory.calls.count("contacts") == 2
        assert model.await_args.args[1]["semantic"]["has_verified_previous_group"]
        assert not any(s in str(model.await_args) for s in (PHONE, EMAIL, MASKED_PHONE, FIRST, OTHER))
        with sqlite3.connect(config.db_path) as db:
            for row, in db.execute("SELECT result_json FROM chat_turn"):
                assert all(value not in row for value in (PHONE, EMAIL, MASKED_PHONE, MASKED_EMAIL))
        change(config, permissions=[])
        headers = login(client)
        assert send(client, path, headers, payload["message"], "three")["status"] == "denied"
        assert MASKED_EMAIL not in client.get(path, headers=headers).text
        assert directory.calls.count("contacts") == 2
        model.assert_awaited_once()


@pytest.mark.parametrize("revoke", [False, True])
def test_scope_answer_keeps_only_verified_field_and_uses_live_permission(config, revoke):
    from Backend.changfeng.tests.test_profile_display import MASKED_EMAIL, MASKED_PHONE

    change(config, student_scope=[FIRST], permissions=["contact.read"])
    model = contact_model()
    app, _, directory = profile_app(config, model=model)
    directory.visible = {FIRST, OTHER}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        for i, question in enumerate(("那他们的邮箱呢", "是的")):
            result = send(client, path, headers, question, str(i))
            assert result["status"] == "needs_info" and "邮箱" in result["reply"]["text"]
            assert "contacts" not in directory.calls
        if revoke:
            change(config, permissions=[])
            headers = login(client)
        answer = send(client, path, headers, "查看本人所带的全部学生", "scope")
        assert answer["status"] == ("denied" if revoke else "answered")
        assert str(answer).count(MASKED_EMAIL) == int(not revoke)
        assert MASKED_PHONE not in str(answer) and "roster" not in directory.calls
        model.assert_awaited_once()


@pytest.mark.parametrize("revoke", [False, True])
def test_field_only_answer_cannot_expand_a_revalidated_group(config, revoke):
    from Backend.changfeng.tests.test_profile_display import MASKED_EMAIL, MASKED_PHONE

    change(config, student_scope=[FIRST, OTHER], permissions=["contact.read"])
    app, _, directory = profile_app(config)
    directory.visible = {FIRST}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        assert send(client, path, headers, "我的学生名单", "first")["status"] == "answered"
        for i, text in enumerate(("他们的电话还是邮箱", "是的")):
            assert send(client, path, headers, text, str(i))["status"] == "needs_info"
        directory.visible = {OTHER} if revoke else {FIRST, OTHER}
        answer = send(client, path, headers, "只看邮箱", "field")
        assert answer["status"] == ("needs_info" if revoke else "answered")
        assert directory.calls.count("contacts") == int(not revoke)
        assert str(answer).count(MASKED_EMAIL) == int(not revoke)
        assert MASKED_PHONE not in str(answer)


def test_new_session_switch_and_cancellation_clear_group_fields(config):
    change(config, student_scope=[FIRST], permissions=["contact.read"])
    app, _, directory = profile_app(config, model=contact_model())
    directory.visible = {FIRST}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        assert send(client, path, headers, "我的学生名单", "one")["status"] == "answered"
        other = session(client, headers)
        assert send(client, other, headers, "那他们的邮箱呢", "other")["status"] == "needs_info"
        assert send(client, path, headers, "他们的电话还是邮箱", "two")["status"] == "needs_info"
        send(client, path, headers, "算了，不查了", "cancel")
        send(client, path, headers, "邮箱", "field")
        assert send(client, other, headers, "我的学生名单", "switch")["status"] == "answered"
        assert "contacts" not in directory.calls


def test_field_confirmation_requires_the_exact_source_even_if_an_older_list_is_visible(config):
    change(config, student_scope=[FIRST, OTHER], permissions=["contact.read"])
    app, _, directory = profile_app(config)
    directory.visible = {FIRST, OTHER}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        first = send(client, path, headers, "我的学生名单", "old")
        directory.visible = {FIRST}
        latest = send(client, path, headers, "我的学生名单", "current")
        prompt = send(client, path, headers, "他们的电话还是邮箱", "ask")
        assert prompt["status"] == "needs_info"
        with sqlite3.connect(config.db_path) as db:
            state = json.loads(db.execute("SELECT state_json FROM chat_session WHERE id=?",
                                          (prompt["session_id"],)).fetchone()[0])
            snapshot = state["intent_snapshot"]
            assert snapshot["pending_group_turn_id"] == latest["request_id"]
            assert FIRST not in str(snapshot) and OTHER not in str(snapshot)
            # Simulate stale linkage without deleting the original message or its task index.
            snapshot["pending_group_turn_id"] = first["request_id"]
            db.execute("UPDATE chat_session SET state_json=? WHERE id=?",
                       (json.dumps(state), prompt["session_id"]))
        directory.visible = {FIRST, OTHER}
        result = send(client, path, headers, "邮箱", "answer")
        assert result["status"] == "needs_info" and "contacts" not in directory.calls
        assert first["request_id"] not in str(result)
