"""Run the Mock workbench without a moderation model, using the real review checkpoints."""
import asyncio
import logging
import sqlite3
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from Backend.common.config import Settings
from Backend.common.main import create_app
from Backend.common.models import ApprovedReply, PublishedTurn
from Backend.common.tests.test_identity import config as config, login, send, session
from Backend.moderation.local_review import LocalReviewDetector
from Backend.moderation.review import CONTACT_PLACEHOLDER, ContentReviewer, ReviewRequest
from scripts.run_local import check_models


def test_dev_defaults_and_explicit_provider(monkeypatch, tmp_path):
    for name in ("ENV", "AUTH_MODE", "REVIEW_PROVIDER", "INTENT_MODEL_ENABLED", "REPLY_MODEL_ENABLED"):
        monkeypatch.delenv("CHANGFENG_" + name, raising=False)
    default = Settings(_env_file=None, db_path=tmp_path / "chat.db")
    assert default.review_provider == "rules-only"
    assert asyncio.run(check_models(default))
    for values in (dict(env="prod"), dict(auth_mode="dev_token")):
        assert Settings(_env_file=None, **values).review_provider != "rules-only"
        with pytest.raises(ValueError, match="rules-only"):
            Settings(_env_file=None, **values, review_provider="rules-only")
        with pytest.raises(ValueError, match="rules-only"):
            create_app(default.model_copy(update=values))
    monkeypatch.setenv("CHANGFENG_REVIEW_PROVIDER", "ollama")
    assert Settings(_env_file=None).review_provider == "ollama"


def test_rules_only_checks_both_directions_with_no_model_or_raw_history(config, caplog):
    config.review_provider = "rules-only"
    reviewer = AsyncMock(side_effect=AssertionError("semantic model called"))
    called = []

    async def handle(message, context):
        called.append(message.message)
        return PublishedTurn(status="answered", approved_message=message.message,
                             reply=ApprovedReply(message_id="demo", text="请联系 test@example.org"))

    with caplog.at_level(logging.INFO, logger="Backend.moderation.review"), TestClient(
        create_app(config, handle_turn=handle, semantic_review=reviewer)
    ) as client:
        headers = login(client)
        path = session(client, headers)
        for i, text in enumerate(("用 13800138000 查询学生信息", "test@example.org", "座机为010-12345678")):
            result = send(client, path, headers, text, f"stop{i}")
            assert result["status"] == "revise" and "reply" not in result
        question = "查学业，手机号 13800138000，范围是上学期"
        result = send(client, path, headers, question, "ok")
        assert result["reply"]["text"] == f"请联系 {CONTACT_PLACEHOLDER}"
        assert {s["step"]: s["state"] for s in result["processing_steps"]} == {
            "input_rules": "redacted", "input_decision": "allowed",
            "output_rules": "redacted", "output_decision": "allowed",
        }
        history = client.get(path, headers=headers).text
        with sqlite3.connect(config.db_path) as db:
            stored = str(db.execute("SELECT result_json FROM chat_turn").fetchall())
        assert "/rules-only" in caplog.text
        assert all(value not in history + stored + caplog.text for value in
                   ("test@example.org", "13800138000", "010-12345678"))
        reviewer.assert_not_awaited()
        assert called == ["查学业，范围是上学期"]


@pytest.mark.parametrize("content", [
    {"text": "test@example.org"},
    {"text": "请核对通知", "citations.0.quote": "请联系 test@example.org"},
    {"text": "请核对通知", "missing_fields.0": "13800138000"},
])
def test_no_publication_of_contact_only_or_changed_evidence(content):
    reviewer = ContentReviewer(LocalReviewDetector.from_file(), None, 1, rules_only=True)
    result = asyncio.run(reviewer.review(ReviewRequest("r", "output", content)))
    assert result.decision == "block" and result.approved_content is None


def test_rule_failure_and_semantic_failure_are_both_closed():
    detector = Mock()
    detector.inspect.side_effect = ValueError("local failure")
    request = ReviewRequest("test", "input", {"message": "查学业"})
    for reviewer in (
        ContentReviewer(detector, None, 1, rules_only=True),
        ContentReviewer(LocalReviewDetector.from_file(), AsyncMock(side_effect=TimeoutError), 1),
        ContentReviewer(LocalReviewDetector.from_file(), None, 1),
    ):
        result = asyncio.run(reviewer.review(request))
        assert result.decision == "unavailable" and result.approved_content is None


def test_topic_is_clarified_before_business_in_rule_mode(config):
    config.review_provider = "rules-only"
    config.intent_preview = True
    with TestClient(create_app(config)) as client:
        headers = login(client)
        result = send(client, session(client, headers), headers, "全国两会", "topic")
        assert result["status"] == "needs_info"
        assert "通知" in result["reply"]["text"]
