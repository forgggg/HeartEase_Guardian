"""Protect the public HTTP contract and compatibility during the common-backend split."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from Backend.changfeng import main as legacy
from Backend.changfeng.models import SendMessage as LegacyMessage
from Backend.changfeng.store import SQLiteChatStore as LegacyStore
from Backend.common import main
from Backend.common.auth import get_counselor
from Backend.common.config import Settings
from Backend.common.models import SendMessage
from Backend.common.store import SQLiteChatStore

SESSIONS = "/v1/chat/sessions"
ALERTS = "/v1/chat/alerts"
OWNER = {"Authorization": "Bearer token-one"}
QUESTION = {"message": "你好，长风", "client_message_id": "test-1"}


def config(tmp_path, **changes):
    values = dict(
        env="dev", db_path=tmp_path / "chat.sqlite3", demo_reply=True, intent_preview=False,
        review_provider="local", auth_mode="dev_token", dev_tokens={"one": "token-one", "two": "token-two"},
    )
    return Settings(_env_file=None, **(values | changes))


def test_old_and_new_imports_share_one_application_and_store():
    assert legacy.app is main.app
    assert legacy.create_app is main.create_app
    assert legacy.get_counselor is get_counselor
    assert LegacyMessage is SendMessage
    assert LegacyStore is SQLiteChatStore
    root = Path(__file__).resolve().parents[3]
    old = root / "Backend" / "changfeng"
    assert Settings.model_config["env_file"] == (root / ".env", old / ".env")
    assert Settings.model_config["env_prefix"] == "CHANGFENG_"
    assert Settings.model_fields["db_path"].default == old / "var" / "chat.sqlite3"


def test_automatic_preview_login_is_mock_only(tmp_path):
    for mode in ("mock", "dev_token"):
        with TestClient(main.create_app(config(tmp_path, auth_mode=mode))) as client:
            html = client.get("/").text
            assert ('data-preview-token="xaut"' in html) == (mode == "mock")
            assert "token-one" not in html
            assert "token-two" not in html


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_every_chat_and_alert_route_requires_identity(tmp_path, env):
    paths = {
        SESSIONS: ["post"],
        SESSIONS + "/{session_id}/messages": ["get", "post"],
        ALERTS: ["get"],
        ALERTS + "/summary": ["get"],
        ALERTS + "/refresh": ["post"],
        ALERTS + "/{event_id}/read": ["post"],
    }
    with TestClient(main.create_app(config(tmp_path, env=env))) as client:
        assert client.get("/").status_code == 200
        schema = client.get("/openapi.json").json()["paths"]
        assert set(schema) == set(paths)
        for path, methods in paths.items():
            assert set(schema[path]) == set(methods)
            for method in methods:
                assert schema[path][method]["security"] == [{"HTTPBearer": []}]
                url = path.format(session_id="unknown", event_id="unknown")
                headers = {"X-Counselor-ID": "one", **(OWNER if env == "prod" else {})}
                response = client.request(method, url, headers=headers, json=QUESTION)
                assert response.status_code == 401
                assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("tokens, presented", [
    ({"one": "token-one", "two": "token-one"}, "token-one"),
    ({" ": "token-one"}, "token-one"),
    ({"one": " "}, " "),
])
def test_dev_identity_must_be_unique_and_nonempty(tmp_path, tokens, presented):
    with TestClient(main.create_app(config(tmp_path, dev_tokens=tokens))) as client:
        assert client.post(SESSIONS, headers={"Authorization": f"Bearer {presented}"}).status_code == 401


def test_reject_duplicate_authorization_and_spoofed_ownership(tmp_path):
    with TestClient(main.create_app(config(tmp_path))) as client:
        headers = [("Authorization", "Bearer token-one"), ("Authorization", "Bearer token-two")]
        assert client.post(SESSIONS, headers=headers).status_code == 401
        session = client.post(SESSIONS, headers=OWNER).json()
        url = f"{SESSIONS}/{session['session_id']}/messages"
        spoof = {"Authorization": "Bearer token-two", "X-Counselor-ID": "one"}
        assert client.get(url + "?counselor_id=one", headers=spoof).status_code == 404
        assert client.post(url, headers=spoof, json=QUESTION).status_code == 404
        invalid = client.post(url, headers=OWNER, json={**QUESTION, "counselor_id": "two"})
        assert invalid.status_code == 422 and QUESTION["message"] not in invalid.text
        assert client.get(url, headers=OWNER).json() == {**session, "items": []}


def test_resume_session_and_replay_across_entrypoints(tmp_path):
    settings = config(tmp_path)
    with TestClient(legacy.create_app(settings), headers=OWNER) as client:
        session_id = client.post(SESSIONS).json()["session_id"]
        url = f"{SESSIONS}/{session_id}/messages"
        first = client.post(url, json=QUESTION)
        request_id = first.headers["x-request-id"]
        assert first.headers["x-accel-buffering"] == "no"
        assert first.headers["cache-control"] == "no-store"
        assert first.headers["content-type"].startswith("text/event-stream")
        history = client.get(url).json()
        assert history["version"] == 1
        assert history["items"][0]["status"] == "answered"

    # With the demo handler off, only a saved round can return the original answer.
    with TestClient(main.create_app(config(tmp_path, demo_reply=False)), headers=OWNER) as client:
        replay = client.post(url, json=QUESTION)
        assert replay.headers["x-request-id"] == request_id
        first_frame, *_, last_frame = replay.text.strip().split("\n\n")
        assert first_frame.startswith("event: accepted\n")
        assert json.loads(first_frame.split("data: ", 1)[1])["replayed"] is True
        assert last_frame.startswith("event: done\n")
        assert json.loads(last_frame.split("data: ", 1)[1])["reply"] == history["items"][0]["reply"]
        assert client.post(url, json={**QUESTION, "message": "另一个问题"}).status_code == 409
        assert client.get(url).json() == history
