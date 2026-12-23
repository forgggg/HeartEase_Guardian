"""No real HTTP requests, model settings or personal data required."""

import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from Backend.changfeng.harness import ServiceUnavailable, StudentService
from Backend.common.main import create_app
from Backend.common.tests.test_identity import change, login, profile_app, send, session
from Backend.common.tests.test_identity import config as config  # noqa: PLC0414
from scripts import run_local


def test_unconfigured_services_do_not_break_standalone_chat(config):
    with TestClient(create_app(config)) as client:
        assert client.get("/health").json() == {"status": "ok", "service": "common"}
        result = client.get("/health/ready")
        assert result.status_code == 503
        assert result.json()["checks"] == {"academic": "not_configured", "career": "not_configured"}
        assert login(client)


@pytest.mark.parametrize(("status", "expected"), [
    (200, "ok"), (401, "unauthorized"), (403, "unauthorized"),
    (503, "unavailable"), (0, "unavailable"), (204, "unavailable"), (-1, "invalid_response"),
])
def test_readiness_uses_authenticated_empty_scope_and_is_not_cached(config, monkeypatch, status, expected):
    app, academic, directory = profile_app(config)
    original = StudentService._post
    calls = []

    async def probe(service, action, owner, request_id, **fields):
        assert action == "visibility" and fields == {"student_ids": []}
        calls.append(service.name)
        if service.name == "career":
            if status == 0:
                raise TimeoutError
            if status == -1:
                return httpx.Response(200, json={"student_ids": ["unexpected"]})
            if status != 200:
                return httpx.Response(status, text="private diagnostic")
        return await original(service, action, owner, request_id, **fields)

    monkeypatch.setattr(StudentService, "_post", probe)
    with TestClient(app) as client:
        result = client.get("/health/ready")
        assert result.status_code == (200 if expected == "ok" else 503)
        assert result.headers["cache-control"] == "no-store"
        assert result.json()["checks"] == {"academic": "ok", "career": expected}
        assert sorted(calls) == ["academic", "career"]
        assert all(s not in result.text for s in ("unexpected", "private", "owner", "service-token"))
        status = 200
        assert client.get("/health/ready").status_code == 200
        assert not academic.overview_calls and set(directory.calls) == {"visibility"}


def test_profile_outage_retains_approved_question_but_never_creates_an_answer(config, monkeypatch):
    change(config, student_scope=["S001"], permissions=[])
    app, academic, directory = profile_app(config)
    original = StudentService._post
    down = {"academic", "career"}
    calls = []

    async def simulate(service, action, *args, **kwargs):
        calls.append((service.name, action))
        if service.name in down:
            raise ServiceUnavailable
        return await original(service, action, *args, **kwargs)

    monkeypatch.setattr(StudentService, "_post", simulate)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        question = "查询王浩龙的个人信息"
        result = send(client, path, headers, question, "first")
        assert result["status"] == "unavailable" and "reply" not in result
        assert "学海和鹏程" in result["notice"]
        assert sorted(calls) == [("academic", "resolve"), ("career", "resolve")]
        item, = client.get(path, headers=headers).json()["items"]
        assert item["message"] == question and "reply" not in item
        assert send(client, path, headers, question, "first") == result
        assert len(calls) == 2
        down.remove("academic")
        second = send(client, path, headers, "查询张晨的个人信息", "second")
        assert second["status"] == "partial"
        assert academic.overview_calls == ["S001"]
        down.clear()
        directory.visible.clear()
        academic.visible.clear()
        third = send(client, path, headers, "查询张晨的个人信息", "third")
        assert third["status"] == "no_evidence" and "未找到" in third["reply"]["text"]


@pytest.mark.parametrize("found", [False, True])
def test_profile_question_visible_in_place_but_only_topic_is_recalled(config, found):
    change(config, student_scope=["S001"], permissions=[])
    app, academic, directory = profile_app(config)
    academic.visible = directory.visible = {"S001"} if found else set()
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        q = "查询张晨的个人信息"
        first = send(client, path, headers, q, "first")
        assert first["status"] == ("answered" if found else "no_evidence")
        item, = client.get(path, headers=headers).json()["items"]
        assert item["message"] == q
        recap = send(client, path, headers, "我刚刚都问了你哪些问题", "recall")["reply"]["text"]
        assert "学生画像" in recap and "张晨" not in recap and "S001" not in recap
        if found:
            academic.visible.clear()
            assert all("message" not in row for row in client.get(path, headers=headers).json()["items"])


def test_service_loss_after_startup_does_not_stop_chat(monkeypatch, capsys):
    children = {name: Mock() for name in run_local.PORTS}
    children["academic"].poll.return_value = 1
    children["career"].poll.return_value = None
    children["common"].poll.side_effect = [None, None, 1]
    monkeypatch.setattr(run_local.time, "sleep", lambda _: None)
    with pytest.raises(RuntimeError, match="公共后端已退出"):
        run_local.monitor(children)
    assert capsys.readouterr().err.count("学海已退出") == 1
    for child in children.values():
        child.terminate.assert_not_called()


@pytest.mark.parametrize(("exception", "expected"), [
    (TimeoutError(), "意图识别服务"), (ValueError(), "查询条件"),
])
def test_intent_failure_is_distinct_from_student_data_outage(config, exception, expected):
    model = AsyncMock(side_effect=exception)
    app, academic, directory = profile_app(config, model=model)
    with TestClient(app) as client:
        headers = login(client)
        path = session(client, headers)
        question = "把这个事情弄明白"
        result = send(client, path, headers, question, "intent")
        assert result["status"] == "unavailable" and expected in result["notice"]
        assert client.get(path, headers=headers).json()["items"][0]["message"] == question
        assert not academic.overview_calls and not directory.calls


def test_launcher_does_not_send_keys_to_other_services():
    first, second = run_local.environments(), run_local.environments()
    for name in ("academic", "career"):
        key = name.upper() + "_HARNESS_TOKEN"
        assert first[name][key] == first["common"]["CHANGFENG_" + key]
        assert first[name][key] != second[name][key]
        assert first[name][key] not in json.dumps(first["career" if name == "academic" else "academic"])


def test_occupied_port_prevents_starting_any_child(monkeypatch):
    import socket

    with socket.socket() as sock:
        sock.bind((run_local.HOST, 0))
        sock.listen()
        monkeypatch.setitem(run_local.PORTS, "academic", sock.getsockname()[1])
        monkeypatch.setattr(run_local, "local_settings", lambda: None)
        monkeypatch.setattr(run_local.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected spawn"))
        with pytest.raises(RuntimeError, match="无法绑定"):
            run_local.run(None)
