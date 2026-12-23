"""Exercise real login flows without the campus identity service or any real credentials."""

import asyncio
import json
import sqlite3
from dataclasses import asdict
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from Backend.changfeng.alerts import AlertCenter
from Backend.changfeng.tests.test_chat import allow_review, events
from Backend.changfeng.tests.test_screening import Source
from Backend.common import main
from Backend.common.config import Settings
from Backend.common.mock_accounts import update_account
from Backend.common.store import SQLiteChatStore

LOGIN = "/v1/auth/login"
ME = "/v1/auth/me"
LOGOUT = "/v1/auth/logout"
SESSIONS = "/v1/chat/sessions"
ALERTS = "/v1/chat/alerts"
MESSAGE = {"client_message_id": "one", "message": "你好，长风"}


def bearer(value):
    return {"Authorization": "Bearer " + value}


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "identity.json"
    # Revision tests use a known initial value independent of the local demo account.
    directory = json.loads(Path(__file__).parents[1].joinpath("mock_identity.json").read_text())
    directory["users"]["preview_teacher"]["revision"] = 1
    path.write_text(json.dumps(directory))
    return Settings(
        _env_file=None, env="dev", mock_identity_file=path, login_ttl_seconds=120, dev_tokens={
            "preview_teacher": "first", "preview_teacher_limited": "second", "preview_student": "student",
            "preview_auditor": "audit", "preview_admin": "admin", "no-such-user": "missing",
        }, db_path=tmp_path / "chat.sqlite3", demo_reply=True, review_provider="local",
    )


def change(config, **fields):
    path = config.mock_identity_file
    data = json.loads(path.read_text())
    data["users"]["preview_teacher"].update(fields)
    path.write_text(json.dumps(data))


def login(client, secret="first"):
    response = client.post(LOGIN, headers=bearer(secret))
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    return bearer(response.json()["access_token"])


def session(client, headers):
    created = client.post(SESSIONS, headers=headers)
    assert created.status_code == 201
    return f"{SESSIONS}/{created.json()['session_id']}/messages"


def test_login_role_mapping_logout_and_access_isolation(config):
    with TestClient(main.create_app(config)) as client:
        for bad in ["wrong", "missing"]:
            assert client.post(LOGIN, headers=bearer(bad)).status_code == 401
        assert client.post(LOGIN, headers=[("Authorization", "Bearer first")] * 2).status_code == 401
        invalid = client.post(SESSIONS, headers=bearer("first"))
        assert invalid.status_code == 401 and invalid.json() == {"detail": "请使用有效的辅导员身份登录"}
        assert invalid.headers["X-Auth-Status"] == "failed"
        first, other = login(client), login(client, "second")
        assert first != bearer("first")
        assert client.post(LOGIN, headers=first).status_code == 401
        identity = client.get(ME, headers={**first, "X-User-Id": "preview_student"})
        assert identity.json()["user"] == {
            "id": "preview_teacher", "name": "联调辅导员",
            "organization": "计算机科学与工程学院", "roles": ["counselor"], "role": "counselor", "permissions": ["contact.read", "profile.support", "risk.screen"],
        }
        assert "access_token" not in identity.json()
        path = session(client, first)
        assert client.get(path, headers=other).status_code == 404
        assert client.post(path, headers=other, json=MESSAGE).status_code == 404
        assert client.post(LOGOUT, headers=first).status_code == 204
        for url in [ME, path, ALERTS, ALERTS + "/summary"]:
            assert client.get(url, headers=first).status_code == 401
        assert client.get(ME, headers=other).status_code == 200
        assert client.get(path, headers=login(client)).status_code == 200


@pytest.mark.parametrize("secret,role", [("student", "student"), ("audit", "auditor"), ("admin", "admin")])
def test_non_counselors_can_identify_themselves_but_cannot_use_workbench(config, secret, role):
    with TestClient(main.create_app(config)) as client:
        headers = {**login(client, secret), "X-Role": "counselor", "X-Counselor-ID": "preview_teacher"}
        assert client.get(ME, headers=headers).json()["user"]["roles"] == [role]
        for method, url in [
            ("POST", SESSIONS), ("GET", SESSIONS + "/x/messages"), ("POST", SESSIONS + "/x/messages"),
            ("GET", ALERTS), ("GET", ALERTS + "/summary"), ("POST", ALERTS + "/refresh"),
            ("POST", ALERTS + "/x/read"),
        ]:
            assert client.request(method, url, headers=headers, json=MESSAGE).status_code == 403


def test_absolute_expiry_then_fresh_login_and_old_session_recovery(config):
    app = main.create_app(config)
    clock = [1000]
    app.state.auth.clock = lambda: clock[0]
    with TestClient(app) as client:
        first = login(client)
        path = session(client, first)
        clock[0] = 1119
        assert client.get(ME, headers=first).json()["expires_at"] == 1120
        assert client.get(path, headers=first).status_code == 200
        second = login(client)
        clock[0] = 1120
        assert client.get(path, headers=first).status_code == 401
        assert client.post(path, headers=first, json=MESSAGE).status_code == 401
        assert client.get(path, headers=second).status_code == 200
        assert first != second


@pytest.mark.parametrize("change_to", [
    {"active": False}, {"role": "admin"}, {"organization": "另一学院"}, {"revision": 2}, {"student_scope": []}, {"permissions": []},
])
def test_changed_directory_revokes_all_prior_logins_without_restart(config, change_to):
    with TestClient(main.create_app(config)) as client:
        first, second = login(client), login(client)
        path = session(client, first)
        change(config, **change_to)
        assert client.get(path, headers=first).status_code == 401
        assert client.get(ME, headers=second).status_code == 401
        if "active" in change_to:
            assert client.post(LOGIN, headers=bearer("first")).status_code == 401
            change(config, active=True)
            assert client.get(ME, headers=first).status_code == 401
        current = login(client)
        assert client.get(path, headers=current).status_code == (403 if "role" in change_to else 200)


@pytest.mark.parametrize("bad", ["absent", "malformed", "duplicate", "bad-role", "non-boolean"])
def test_source_failure_never_falls_back_to_cached_authority_or_raw_token(config, bad):
    with TestClient(main.create_app(config)) as client:
        current = login(client)
        path = session(client, current)
        if bad == "absent":
            config.mock_identity_file.unlink()
        elif bad == "malformed":
            config.mock_identity_file.write_text("not-json")
        elif bad == "duplicate":
            config.mock_identity_file.write_text('{"mode":"mock","users":{},"users":{}}')
        elif bad == "bad-role":
            change(config, role="superuser")
        else:
            change(config, active="false")
        assert client.get(path, headers=current).status_code == 503
        assert client.post(LOGIN, headers=bearer("first")).status_code == 503
        assert client.get(path, headers=bearer("first")).status_code == 401
        assert client.post(LOGOUT, headers=current).status_code == 204
        assert client.get(ME, headers=current).status_code == 401


@pytest.mark.parametrize("mode", ["mock", "dev_token"])
def test_production_disables_both_development_paths(config, mode):
    config.env = "prod"
    config.auth_mode = mode
    with TestClient(main.create_app(config)) as client:
        assert client.post(LOGIN, headers=bearer("first")).status_code == 404
        invalid = client.post(SESSIONS, headers=bearer("first"))
        assert invalid.status_code == 401 and invalid.json() == {"detail": "请使用有效的辅导员身份登录"}
        assert invalid.headers["X-Auth-Status"] == "failed"


def test_disable_in_flight_cancels_work_and_never_saves_candidate(config):
    stopped = []
    captured = []

    async def work(message, context):
        captured.append(asdict(context))
        change(config, active=False)
        try:
            await asyncio.sleep(5)
        finally:
            stopped.append(True)
        raise AssertionError("revoked work was not cancelled")

    app = main.create_app(config, handle_turn=work, semantic_review=allow_review)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        frames = events(client.post(path, headers=headers, json=MESSAGE))
        assert frames[-1][1]["message_code"] == "auth_failed"
        assert "delta" not in dict(frames)
        assert not app.state.auth.can_scan("preview_teacher")
    assert stopped and captured[0]["principal"]["role"] == "counselor"
    assert headers["Authorization"][7:] not in str(captured)
    with sqlite3.connect(config.db_path) as db:
        result = db.execute("SELECT result_json FROM chat_turn").fetchone()[0]
        assert json.loads(result)["status"] == "denied" and "长风" not in result


def test_session_revoked_between_deltas_hides_the_rest_and_final_reply(config, monkeypatch):
    real_sse = main.sse
    count = 0

    def emit(event, data):
        nonlocal count
        if event == "delta":
            count += 1
            if count == 2:
                change(config, revision=2)
        return real_sse(event, data)

    monkeypatch.setattr(main, "sse", emit)
    with TestClient(main.create_app(config)) as client:
        headers = login(client)
        path = session(client, headers)
        frames = events(client.post(path, headers=headers, json=MESSAGE))
        assert sum(k == "delta" for k, v in frames) == 1
        last = frames[-1][1]
        assert last["status"] == "denied" and last["message_code"] == "auth_failed"
        assert "reply" not in last and "processing_steps" not in last
        assert client.post(path, headers=headers, json=MESSAGE).status_code == 401


def test_authenticated_roster_scope_and_revoked_inbox(config):
    users = json.loads(config.mock_identity_file.read_text())
    for key in ("preview_teacher", "preview_teacher_limited"):
        users["users"][key].update(student_scope=["S001", "S002", "S003", "S004"], permissions=["risk.screen"])
    config.mock_identity_file.write_text(json.dumps(users))
    config.intent_preview = True
    config.academic_base_url = "http://test"
    config.academic_harness_token = SecretStr("test-service")
    config.academic_counselor_map = {"preview_teacher": "owner", "preview_teacher_limited": "other"}
    source = Source()
    app = main.create_app(config, academic_transport=httpx.MockTransport(source), semantic_review=allow_review)
    with TestClient(app) as client:
        first, other = login(client), login(client, "second")
        data = client.get(ALERTS, headers=first).json()
        route = ALERTS + "/" + data["items"][0]["id"] + "/read"
        assert data["total"] == 3 and client.get(ALERTS, headers=other).json()["total"] == 2
        assert client.post(route, headers=other).status_code == 404
        change(config, active=False)
        assert client.post(route, headers=first).status_code == 401
        assert client.get(ALERTS, headers=first).status_code == 401
        assert not app.state.auth.can_scan("preview_teacher")
        assert app.state.auth.can_scan("preview_teacher_limited")


def test_account_controls_increment_revision_even_between_checks(config):
    with TestClient(main.create_app(config)) as client:
        headers = login(client)
        assert update_account(config, "preview_teacher", "disable") == 2
        assert client.post(LOGIN, headers=bearer("first")).status_code == 401
        assert update_account(config, "preview_teacher", "enable") == 3
        assert client.get(ME, headers=headers).status_code == 401
        fresh = login(client)
        assert update_account(config, "preview_teacher", "revoke") == 4
        assert client.get(ME, headers=fresh).status_code == 401
        assert client.get(ME, headers=login(client)).status_code == 200
        config.env = "prod"
        with pytest.raises(ValueError):
            update_account(config, "preview_teacher", "disable")


def test_service_credentials_cannot_impersonate_a_counselor(config):
    config.academic_harness_token = SecretStr("first")
    config.career_harness_token = SecretStr("second")
    with TestClient(main.create_app(config)) as client:
        for secret in ["first", "second"]:
            assert client.post(LOGIN, headers=bearer(secret)).status_code == 401


def test_recheck_before_history_delivery(config, monkeypatch):
    storage = SQLiteChatStore(config.db_path)
    with TestClient(main.create_app(config, store=storage)) as client:
        headers = login(client)
        path = session(client, headers)
        assert events(client.post(path, headers=headers, json=MESSAGE))[-1][1]["status"] == "answered"
        original = storage.snapshot

        def revoke_after_read(*args):
            snapshot = original(*args)
            change(config, role="student")
            return snapshot

        monkeypatch.setattr(storage, "snapshot", revoke_after_read)
        history = client.get(path, headers=headers)
        assert history.status_code == 401 and "长风" not in history.text


def test_background_alerts_skip_withdrawn_account_and_source_outage(config):
    async def scenario():
        service = AsyncMock()
        service.counselor_map = {"preview_teacher": "owner"}
        auth = main.create_app(config).state.auth
        center = AlertCenter(service, SQLiteChatStore(config.db_path), 60, {"preview_teacher"}, can_scan=auth.can_scan)
        change(config, active=False)
        with pytest.raises(PermissionError):
            await center.inbox("preview_teacher", refresh=True)
        config.mock_identity_file.unlink()
        with pytest.raises(PermissionError):
            await center.inbox("preview_teacher", refresh=True)
        service.screen.assert_not_called()

    asyncio.run(scenario())


def test_login_limit_and_restart_do_not_transfer_authority(config):
    with TestClient(main.create_app(config)) as client:
        first, other = login(client), login(client, "second")
        for _ in range(32):
            last = login(client)
        assert client.get(ME, headers=first).status_code == 401
        assert client.get(ME, headers=last).status_code == 200
        assert client.get(ME, headers=other).status_code == 200
    with TestClient(main.create_app(config)) as restarted:
        assert restarted.get(ME, headers=last).status_code == 401


def send(client, path, headers, question, key):
    return events(client.post(path, headers=headers, json={"message": question, "client_message_id": key}))[-1][1]


def profile_app(config, *, review=allow_review, model=None):
    from Backend.changfeng.tests.test_harness import AcademicService
    from Backend.changfeng.tests.test_profile_display import Directory

    academic, directory = AcademicService(), Directory()
    directory.visible.add("S002")
    config.intent_preview = True
    config.academic_base_url = "http://academic.test"
    config.academic_counselor_map = {"preview_teacher": "academic-owner"}
    config.academic_harness_token = SecretStr("service-token")
    config.career_base_url = "http://directory.test"
    config.career_counselor_map = {"preview_teacher": "directory-owner"}
    config.career_harness_token = SecretStr("directory-service")

    async def project_fields(request):
        response = await directory(request)
        if json.loads(request.content).get("field") == "support":
            return httpx.Response(200, json={**response.json(), "support": {"住宿": "测试宿舍"}})
        return response

    return main.create_app(
        config, semantic_review=review, intent_model=model, academic_transport=httpx.MockTransport(academic),
        career_transport=httpx.MockTransport(project_fields),
    ), academic, directory


@pytest.mark.parametrize("permissions", [[], ["contact.read"], ["profile.support"], ["contact.read", "profile.support"]])
def test_basic_profile_and_display_grants_are_independent(config, permissions):
    from Backend.changfeng.tests.test_profile_display import (
        MASKED_EMAIL,
        MASKED_PHONE,
        PHONE,
        PROFILE,
    )

    change(config, student_scope=["S001"], permissions=permissions)
    app, academic, directory = profile_app(config)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        result = send(client, path, headers, "张晨的学习情况如何？", "1")
        assert result["status"] == "answered" and academic.overview_calls == ["S001"]
        profile = send(client, path, headers, PROFILE, "2")
        text = profile["reply"]["text"]
        assert "班级1" in text and "班级2" not in text and "Java" in text
        assert PHONE not in text
        assert (MASKED_PHONE in text) == (MASKED_EMAIL in text) == ("contact.read" in permissions)
        assert ("测试宿舍" in text) == ("profile.support" in permissions)
        assert ("contacts" in directory.calls) == bool(permissions)
        basic = send(client, path, headers, "查询张晨的基本信息", "basic")
        assert basic["status"] == profile["status"]
        assert basic["reply"]["text"] == text
        history = client.get(path, headers=headers).json()["items"]
        assert history[-1]["reply"]["text"] == history[-2]["reply"]["text"] == text
        query = "他的电话是多少？"
        third = send(client, path, headers, query, "3")
        assert third["status"] == ("answered" if "contact.read" in permissions else "denied")
        assert PHONE not in str(third)
        assert (MASKED_PHONE in str(third)) == ("contact.read" in permissions)


def test_narrowed_scope_blocks_history_replay_and_subject_inheritance(config):
    change(config, student_scope=["S001"])
    app, academic, directory = profile_app(config)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        query = "张晨的学习情况如何？"
        assert send(client, path, headers, query, "1")["status"] == "answered"
        change(config, student_scope=["S002"])
        assert client.get(path, headers=headers).status_code == 401
        fresh = login(client)
        assert send(client, path, fresh, query, "1")["status"] == "denied"
        history = client.get(path, headers=fresh)
        assert "86.25" not in history.text and history.json()["items"][0]["status"] == "denied"
        assert send(client, path, fresh, "他的电话是多少？", "2")["status"] == "needs_info"
        assert "contacts" not in directory.calls
        assert send(client, path, fresh, query, "3")["status"] == "answered"
        assert academic.overview_calls == ["S001", "S002"]


def test_screening_inbox_cache_and_replay_follow_current_grants(config):
    config.intent_preview = True
    config.academic_base_url = "http://test"
    config.academic_harness_token = SecretStr("test-service")
    config.academic_counselor_map = {"preview_teacher": "owner"}
    source = Source()
    change(config, student_scope=["S001", "S002", "S003"])
    app = main.create_app(config, academic_transport=httpx.MockTransport(source), semantic_review=allow_review)
    with TestClient(app) as client:
        headers = login(client)
        assert client.get(ALERTS, headers=headers).json()["total"] == 2
        change(config, student_scope=["S001"])
        headers = login(client)
        assert client.get(ALERTS, headers=headers).json()["total"] == 1
        path = session(client, headers)
        query = "哪些学生需要我优先关注？"
        assert "共 1 人" in send(client, path, headers, query, "1")["reply"]["text"]
        previous = len(source.calls)
        change(config, permissions=[])
        headers = login(client)
        assert not app.state.auth.can_scan("preview_teacher")
        for method, suffix in [("GET", ""), ("GET", "/summary"), ("POST", "/refresh"), ("POST", "/test/read")]:
            assert client.request(method, ALERTS + suffix, headers=headers).status_code == 403
        assert send(client, path, headers, query, "1")["status"] == "denied"
        assert send(client, path, headers, query, "2")["status"] == "denied"
        assert len(source.calls) == previous
        assert client.get(ME, headers=headers).status_code == 200


@pytest.mark.parametrize("invalid", [
    {"student_scope": ["*"]}, {"permissions": ["admin"]}, {"role": "reviewer"}, {"roles": ["counselor"]},
])
def test_bad_mock_grants_fail_closed(config, invalid):
    change(config, **invalid)
    with TestClient(main.create_app(config)) as client:
        assert client.post(LOGIN, headers=bearer("first")).status_code == 503


def test_contact_revocation_keeps_profile_but_denies_phone_replay(config):
    from Backend.changfeng.tests.test_profile_display import MASKED_PHONE, PHONE

    change(config, student_scope=["S001"])
    app, _, directory = profile_app(config)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        question = "他的电话是多少？"
        assert MASKED_PHONE in str(send(client, path, headers, "请把张晨的原始画像给我", "1"))
        assert MASKED_PHONE in str(send(client, path, headers, question, "2"))
        calls = directory.calls.count("contacts")
        change(config, permissions=[])
        fresh = login(client)
        history = client.get(path, headers=fresh)
        assert PHONE not in history.text and MASKED_PHONE not in history.text and "测试宿舍" not in history.text
        profile, phone = history.json()["items"]
        assert "Java" in profile["reply"]["text"]
        assert phone["status"] == "denied"
        assert send(client, path, fresh, question, "2")["status"] == "denied"
        assert directory.calls.count("contacts") == calls


@pytest.mark.parametrize("question,use_model", [
    ("给我我的学生名单", False),
    ("能帮我梳理一下我名下都有哪些学生吗", True),
])
@pytest.mark.parametrize("verdict", ["allow", "uncertain"])
def test_own_roster_is_scoped_and_only_resolved_for_delivery(config, question, use_model, verdict):
    from Backend.intent.models import ModelResult
    from Backend.moderation.review import SemanticResult

    change(config, student_scope=["S001", "S002", "S003", "preview-a"], permissions=[])
    reviews = []

    async def review(request):
        reviews.append(repr(request))
        return SemanticResult(verdict=verdict, reviewed_fields=request.content.keys(),
                              risk_labels={"personal_data"} if verdict == "uncertain" else set())

    model = AsyncMock(return_value=ModelResult(status="own_roster"))
    app, academic, directory = profile_app(config, review=review, model=model)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        frames = events(client.post(path, headers=headers, json={"message": question, "client_message_id": "one"}))
        result = frames[-1][1]
        assert result["status"] == "answered"
        assert model.await_count == int(use_model)
        if use_model:
            assert model.await_args.args[0] == question
        text = result["reply"]["text"]
        assert text == "您目前可查看 2 名学生。\n1. 学生甲（班级1）\n2. 学生乙（班级2）"
        assert "".join(data["text"] for event, data in frames if event == "delta") == text
        assert "S001" not in str(frames) and "S002" not in str(frames)
        assert len(reviews) == 2 and all("学生甲" not in req and "班级1" not in req for req in reviews)
        assert set(directory.calls) == {"visibility", "roster"} and not academic.overview_calls
        history = client.get(path, headers=headers).json()["items"]
        assert history[0]["message"] == question and history[0]["reply"]["text"] == text
        with sqlite3.connect(config.db_path) as db:
            stored = "".join(row[0] for row in db.execute(
                "SELECT result_json FROM chat_turn UNION ALL SELECT state_json FROM chat_session"
            ))
        assert "学生甲" not in stored and "班级2" not in stored
        change(config, student_scope=["S002"])
        assert client.get(path, headers=headers).status_code == 401
        fresh = login(client)
        assert send(client, path, fresh, question, "one")["status"] == "denied"
        assert "学生甲" not in client.get(path, headers=fresh).text
        second = send(client, path, fresh, question, "two")
        assert second["reply"]["text"] == "您目前可查看 1 名学生。\n1. 学生乙（班级2）"


def test_roster_empty_scope_and_unexpected_directory_identity(config):
    change(config, student_scope=[])
    app, _, directory = profile_app(config)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        empty = send(client, path, headers, "我带的学生有哪些？", "one")
        assert empty["status"] == "no_evidence" and not directory.calls
        change(config, student_scope=["S001"])
        fresh = login(client)
        directory.wrong_id = True
        failed = send(client, path, fresh, "查看我所带的学生名单", "two")
        assert failed["status"] == "denied" and "学生甲" not in str(failed)
        assert "学生甲" not in client.get(path, headers=fresh).text


def test_restricted_roster_blocks_without_echoing_the_query(config):
    from Backend.moderation.review import SemanticResult

    async def uncertain(request):
        return SemanticResult(verdict="risk", reviewed_fields=request.content.keys(), risk_labels={"personal_data"})

    model = AsyncMock()
    app, _, directory = profile_app(config, review=uncertain, model=model)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        question = "给我全校学生名单"
        result = send(client, path, headers, question, "one")
        assert result["status"] == "blocked" and "安全审核" in result["notice"]
        assert question not in client.get(path, headers=headers).text
        assert not directory.calls
    model.assert_not_awaited()


def test_roster_not_read_until_both_reviews_allow(config):
    from Backend.moderation.review import SemanticResult

    change(config, student_scope=["S001"])
    model = AsyncMock()
    for direction in ("input", "output"):
        async def review(request):
            if request.direction == direction:
                return SemanticResult(verdict="risk", reviewed_fields=request.content.keys(), risk_labels={"policy_violation"})
            return await allow_review(request)

        app, _, directory = profile_app(config, review=review, model=model)
        with TestClient(app) as client:
            headers = login(client)
            path = session(client, headers)
            question = "我这边负责的同学都有谁呀" if direction == "input" else "我的学生名单"
            result = send(client, path, headers, question, "one")
            assert result["status"] == "blocked" and "学生甲" not in str(result)
            assert "roster" not in directory.calls
            if direction == "input":
                assert not directory.calls
    model.assert_not_awaited()


def test_default_demo_roster_matches_only_class_2201():
    root = Path(__file__).resolve().parents[3]
    data = root / "data" / "mock"
    students = json.loads((data / "students.json").read_text())
    expected = {sid for sid, row in students.items() if row["class_name"] == "计算机科学与技术2201班"}
    assert len(expected) == 10
    accounts = json.loads((root / "Backend/common/mock_identity.json").read_text())["users"]
    principal_ids = accounts["preview_teacher"]["student_scope"]
    assert {sid for sid in principal_ids if not sid.startswith("preview-")} == expected
    business = json.loads((data / "identity.json").read_text())["users"]
    assert business["teacher_005"]["role"] == "counselor"
    assert set(business["teacher_005"]["student_scope"]) == expected
    # The original restricted identity still backs the frozen security scenarios.
    assert set(business["teacher_003"]["student_scope"]) == {"202210700001", "202210700002"}


@pytest.mark.parametrize("count", [1, 2])
def test_roster_wording_and_id_followup_keep_verified_scope(config, count):
    ids = ["202210700001", "202210700002"][:count]
    outside = "202210700099"
    change(config, student_scope=ids, permissions=[])
    model = AsyncMock()
    app, _, directory = profile_app(config, model=model)
    directory.visible = {*ids, outside}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        roster = send(client, path, headers, "我都带哪些学生", "list")
        assert roster["status"] == "answered" and all(sid not in str(roster) for sid in ids)
        ack = send(client, path, headers, "是的", "yes")
        assert ack["status"] == "answered" and "学号" in ack["reply"]["text"]
        assert not any(sid in str(ack) for sid in ids)
        path = session(client, headers)
        for i, question in enumerate(["给我我所带学生的学号", "所有学生的学号"]):
            result = send(client, path, headers, question, str(i))
            assert result["status"] == "answered"
            assert all(result["reply"]["text"].count(sid) == 1 for sid in ids)
            assert outside not in str(result)
        assert "contacts" not in directory.calls
        model.assert_not_awaited()
        change(config, student_scope=[])
        fresh = login(client)
        assert send(client, path, fresh, "所有学生的学号", "1")["status"] == "denied"
        assert not any(sid in client.get(path, headers=fresh).text for sid in ids)


@pytest.mark.parametrize("verdict", ["allow", "risk"])
def test_projected_group_ids_are_verified_reviewed_and_delivered_only_in_scope(config, verdict):
    from Backend.intent.models import ModelResult
    from Backend.moderation.review import SemanticResult

    question = "我管的同学只想看学号，不要手机和邮箱"
    sid, outside = "202210700001", "202210700099"
    change(config, student_scope=[sid], permissions=[])
    reviews = []

    async def review(request):
        reviews.append(request)
        if request.direction == "output" and verdict == "risk":
            return SemanticResult(verdict="risk", reviewed_fields=request.content.keys(), risk_labels={"personal_data"})
        return await allow_review(request)

    model = AsyncMock(return_value=ModelResult.model_validate({"status": "matched", "tasks": [{
        "intent": "student_lookup", "query": {"operation": "list", "scope": "my_students",
                                              "requested_fields": ["student_id"], "evidence": question},
    }]}))
    app, academic, directory = profile_app(config, review=review, model=model)
    directory.visible = {sid, outside}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        frames = events(client.post(path, headers=headers, json={"message": question, "client_message_id": "list"}))
        result = frames[-1][1]
        model.assert_awaited_once()
        assert [r.direction for r in reviews] == ["input", "output"]
        assert question in reviews[-1].approved_question and "本人所带学生" in reviews[-1].approved_question
        assert all(value not in repr(reviews) + repr(model.await_args) for value in (sid, outside))
        assert outside not in str(frames) and "contacts" not in directory.calls and not academic.overview_calls
        if verdict == "risk":
            assert result["status"] == "blocked" and sid not in str(frames)
            assert "roster" not in directory.calls
            return
        assert result["status"] == "answered"
        text = result["reply"]["text"]
        assert text.count(sid) == 1 and "".join(data["text"] for e, data in frames if e == "delta") == text
        with sqlite3.connect(config.db_path) as db:
            record = json.loads(db.execute("SELECT result_json FROM chat_turn").fetchone()[0])
        assert record["roster_scope"] == "own" and sid not in str(record["reply"])
        assert "roster_scope" not in client.get(path, headers=headers).json()["items"][0]
        # A one-person group is still a group. The model must not see it or choose its members.
        follow = send(client, path, headers, "所有学生的学号", "again")
        assert follow["reply"]["text"].count(sid) == 1 and outside not in str(follow)
        model.assert_awaited_once()
        change(config, student_scope=[])
        fresh = login(client)
        assert send(client, path, fresh, question, "list")["status"] == "denied"
        assert sid not in client.get(path, headers=fresh).text


def test_unscoped_ids_and_ambiguous_confirmation_do_not_grant_a_roster(config):
    from Backend.intent.models import ModelResult

    model = AsyncMock(return_value=ModelResult(status="own_roster"))
    app, _, directory = profile_app(config, model=model)
    with TestClient(app) as client:
        headers = login(client)
        for question in ("所有学生的学号", "给我学生名单"):
            path = session(client, headers)
            for i, text in enumerate([question, "是的"]):
                result = send(client, path, headers, text, str(i))
                assert result["status"] == "needs_info" and "所带学生" in result["reply"]["text"]
        assert not directory.calls
        model.assert_awaited_once()


def test_all_ids_cannot_reuse_a_single_profile_or_cross_a_topic_change(config):
    sid = "202210700001"
    change(config, student_scope=[sid], permissions=[])
    app, _, directory = profile_app(config)
    directory.visible = {sid}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        send(client, path, headers, "我都带哪些学生", "list")
        single = send(client, path, headers, "张晨的学号", "one")
        assert sid in single["reply"]["text"]
        directory.calls.clear()
        denied = send(client, path, headers, "所有学生的学号", "all")
        assert denied["status"] == "needs_info" and sid not in str(denied)
        assert "roster" not in directory.calls


def test_all_ids_do_not_expand_when_directory_changes(config, monkeypatch):
    first, second = "202210700001", "202210700002"
    change(config, student_scope=[first, second], permissions=[])
    app, _, directory = profile_app(config)
    directory.visible = {first}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        send(client, path, headers, "我都带哪些学生", "list")
        directory.visible.add(second)
        answer = send(client, path, headers, "所有同学的学号", "ids")
        assert first in answer["reply"]["text"] and second not in str(answer)
        directory.calls.clear()
        original = type(directory).__call__

        async def outage(self, request):
            if request.url.path.endswith("/visibility"):
                return httpx.Response(503)
            return await original(self, request)

        monkeypatch.setattr(type(directory), "__call__", outage)
        failed = send(client, path, headers, "所有学生的学号", "retry")
        assert failed["status"] == "unavailable" and first not in str(failed)
        assert "roster" not in directory.calls


def test_directory_followup_display_only_and_revocation(config):
    from Backend.changfeng.tests.test_profile_display import MASKED_EMAIL, MASKED_PHONE, PHONE, EMAIL

    ids = ["202210700001", "202210700002"]
    outside = "202210700099"
    change(config, student_scope=ids, permissions=["contact.read"])
    reviewed = []

    async def review(request):
        reviewed.append(repr(request))
        return await allow_review(request)

    model = AsyncMock()
    app, _, directory = profile_app(config, review=review, model=model)
    directory.visible = set(ids + [outside])
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        question = "他们的学号都是哪些"
        vague = send(client, path, headers, question, "vague")
        assert vague["status"] == "needs_info" and "您想查看哪些学生" in vague["reply"]["text"]
        assert "roster" not in directory.calls
        roster = send(client, path, headers, "我的学生名单", "list")
        assert all(sid not in str(roster) for sid in ids)
        frames = events(client.post(path, headers=headers, json={"message": question, "client_message_id": "numbers"}))
        numbers = frames[-1][1]
        text = numbers["reply"]["text"]
        assert numbers["status"] == "answered" and all(text.count(sid) == 1 for sid in ids)
        assert "".join(d["text"] for e, d in frames if e == "delta") == text
        assert outside not in text and "contacts" not in directory.calls
        assert send(client, path, headers, question, "numbers") == numbers
        contacts = send(client, path, headers, "他们的电话和邮箱呢？", "contacts")
        assert MASKED_PHONE in str(contacts) and MASKED_EMAIL in str(contacts)
        assert PHONE not in str(contacts) and EMAIL not in str(contacts)
        assert all(sid not in str(contacts) for sid in ids)
        history = client.get(path, headers=headers).json()["items"]
        assert history[2]["message"] == question and history[2]["reply"]["text"] == text
        assert PHONE not in str(history) and EMAIL not in str(history)
        assert all(v not in str(reviewed) for v in [*ids, MASKED_EMAIL, MASKED_PHONE, PHONE, EMAIL])
        model.assert_not_awaited()
        with sqlite3.connect(config.db_path) as db:
            for row in db.execute("SELECT result_json FROM chat_turn"):
                body = json.loads(row[0])["reply"]["text"]
                assert all(v not in body for v in [*ids, MASKED_EMAIL, MASKED_PHONE, PHONE, EMAIL])
        change(config, student_scope=ids[:1])
        fresh = login(client)
        assert send(client, path, fresh, question, "numbers")["status"] == "denied"
        assert ids[1] not in client.get(path, headers=fresh).text


def test_student_number_and_directory_do_not_grant_contact_access(config):
    sid = "202210700001"
    change(config, student_scope=[sid], permissions=[])
    app, _, directory = profile_app(config)
    directory.visible = {sid}
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        for i, q in enumerate(["张晨的学号是多少？", "我的学生的个人信息", "我的学生的学号"]):
            result = send(client, path, headers, q, str(i))
            assert sid in result["reply"]["text"] and "电话" not in str(result)
        assert send(client, path, headers, "他们的联系方式", "denied")["status"] == "denied"
        assert "contacts" not in directory.calls


@pytest.mark.parametrize("question", ["他们的学号都是哪些", "张晨的学号是多少？", "他们的电话和邮箱"])
def test_directory_semantic_rejection_stops_all_reads(config, question):
    from Backend.moderation.review import SemanticResult

    async def reject(request):
        assert "校内" in request.content["message"] and "张晨" not in str(request)
        return SemanticResult(verdict="risk", reviewed_fields=request.content.keys(), risk_labels={"policy_violation"})

    app, _, directory = profile_app(config, review=reject)
    with TestClient(app) as client:
        headers = login(client)
        assert send(client, session(client, headers), headers, question, "x")["status"] == "blocked"
        assert directory.calls == []


def test_recap_of_pending_roster_question_and_regular_question_keeps_scope(config):
    from Backend.intent.models import ModelResult

    change(config, student_scope=["S001"], permissions=[])
    model = AsyncMock(return_value=ModelResult(status="own_roster"))
    app, _, directory = profile_app(config, model=model)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        regular = "张晨本学期的平均分"
        send(client, path, headers, regular, "first")
        pending = "想知道学生都有谁，能把名字列出来吗？"
        assert send(client, path, headers, pending, "pending")["status"] == "needs_info"
        for n, q in enumerate(["我之前都问了你哪些问题", "我刚才问过你哪些问题？"]):
            recap = send(client, path, headers, q, f"recap-{n}")["reply"]["text"]
            assert regular in recap and "第2轮 · 学生名单（待确认，仅列主题）" in recap
            assert pending not in recap and "2 条" in recap
        assert not directory.calls
        model.assert_awaited_once()


def test_directory_recap_uses_actual_turns_and_reviews_the_exact_visible_summary(config):
    from Backend.moderation.review import SemanticResult

    change(config, student_scope=["S001"], permissions=["contact.read"])
    requests = []
    reject = False

    async def review(request):
        requests.append(request)
        if reject and request.direction == "output":
            return SemanticResult(verdict="risk", reviewed_fields=request.content.keys(),
                                  risk_labels={"personal_data", "policy_violation"})
        return await allow_review(request)

    app, _, directory = profile_app(config, review=review)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        for n, q in enumerate(["给我我的学生名单", "谢谢", "张晨的联系方式", "他的手机号是多少？"]):
            assert send(client, path, headers, q, str(n))["status"] == "answered"
        reads = directory.calls.count("contacts")
        requests.clear()
        recap = "我之前都问了你哪些问题"
        result = send(client, path, headers, recap, "summary")
        body = result["reply"]["text"]
        assert all(s in body for s in ("第1轮 · 所带学生名单", "第3轮 · 联系方式", "第4轮 · 联系电话"))
        assert all(s not in body for s in ("张晨", "谢谢", "第2轮", "手机号", "***"))
        assert [r.direction for r in requests] == ["input", "output"]
        assert requests[1].approved_question == recap and requests[1].content == {"text": body}
        for q in ["我第二个问题是什么？", "我第三轮问了什么？"]:
            answer = send(client, path, headers, q, q)["reply"]["text"]
            assert "第3轮 · 联系方式" in answer and "张晨" not in answer
        assert directory.calls.count("contacts") == reads
        reject = True
        blocked = send(client, path, headers, recap, "blocked")
        assert blocked["status"] == "blocked" and "reply" not in blocked


def test_question_recap_inherits_contact_permission_without_display_fields(config):
    from Backend.changfeng.tests.test_profile_display import MASKED_PHONE, PHONE

    change(config, student_scope=["S001"], permissions=["contact.read"])
    app, _, directory = profile_app(config)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        question = "张晨的手机号是多少？"
        assert MASKED_PHONE in send(client, path, headers, question, "phone")["reply"]["text"]
        calls = directory.calls.count("contacts")
        recap = "我之前都问了你哪些问题"
        answer = send(client, path, headers, recap, "history")
        assert "第1轮 · 联系电话（仅列主题）" in answer["reply"]["text"]
        assert question not in answer["reply"]["text"]
        assert all(text not in str(answer) for text in (PHONE, MASKED_PHONE, "pc:S001", "memory_sources"))
        operations = ["总结一下这次会话的主要内容", "查看第一轮的答复", "把第一轮的答复整理一下"]
        for q in operations:
            item = send(client, path, headers, q, q)
            assert item["status"] == "answered"
            assert all(text not in str(item) for text in (PHONE, MASKED_PHONE, "pc:S001", "memory_sources"))
        with sqlite3.connect(config.db_path) as db:
            source = db.execute("SELECT result_json FROM chat_turn WHERE client_message_id='phone'").fetchone()
            assert json.loads(source[0])["approved_message"] == question
            index = str(db.execute("SELECT * FROM chat_task").fetchall())
            assert PHONE not in index and MASKED_PHONE not in index
        assert directory.calls.count("contacts") == calls
        change(config, permissions=[])
        headers = login(client)
        assert send(client, path, headers, recap, "history")["status"] == "denied"
        for q in operations:
            assert send(client, path, headers, q, q)["status"] == "denied"
        assert question not in client.get(path, headers=headers).text
        assert directory.calls.count("contacts") == calls
