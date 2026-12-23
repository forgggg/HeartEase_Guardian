import asyncio
import hashlib
import json

import httpx
import pytest

from Backend.moderation.local_review import LocalReviewDetector
from Backend.moderation.review import ContentReviewer, ReviewRequest
from Backend.moderation.volcengine import MAX_TEXT_BYTES, VolcengineReviewer

pytest.importorskip("volcenginesdkllmshield")

PRIVACY = {"Category": "103", "Label": "10304000"}
OTHER = {"Category": "101", "Label": "10107000"}


def provider_response(decision, *, risks=None, **result_overrides):
    return {
        "ResponseMetadata": {"RequestId": "test-request"},
        "Result": {
            "Decision": {"DecisionType": decision}, "MsgID": "test-message",
            "RiskInfo": {"Risks": risks}, **result_overrides,
        },
    }


def run_review(send, *, direction="input", content=None):
    async def run():
        provider = VolcengineReviewer(
            region="cn-beijing", app_id="app-fixture", access_key="test-ak", secret_key="test-sk", timeout=1,
            transport=httpx.MockTransport(send),
        )
        reviewer = ContentReviewer(LocalReviewDetector.from_file(), provider, timeout=1)
        try:
            return await reviewer.review(ReviewRequest(
                "chat-fixture", direction, content if content is not None else {"message": "怎么查毕业要求？"},
            ))
        finally:
            await provider.aclose()

    return asyncio.run(run())


@pytest.mark.parametrize(("action", "risks", "decision"), [
    (1, None, "allow"),
    (2, [PRIVACY], "block"),
    (2, [PRIVACY, OTHER], "block"),
    (3, [OTHER], "allow"),
    (3, [PRIVACY], "allow"),
    (4, [PRIVACY], "block"),
    (5, [OTHER], "block"),
])
def test_maps_vendor_decisions(action, risks, decision):
    requests = []

    def send(request):
        requests.append(request)
        assert request.url == (
            "https://cn-beijing.sdk.access.llm-shield.omini-shield.com/v2/moderate?Action=Moderate&Version=2025-08-31"
        )
        assert request.headers["x-content-sha256"] == hashlib.sha256(request.content).hexdigest()
        assert "Credential=test-ak/" in request.headers["authorization"]
        assert "test-sk" not in str(request.headers)
        assert json.loads(request.content) == {
            "Scene": "app-fixture", "UseStream": 0,
            "Message": {"Role": "user", "ContentType": 1, "Content": "怎么查毕业要求？"},
        }
        return httpx.Response(200, json=provider_response(action, risks=risks))

    result = run_review(send)
    assert len(requests) == 1
    assert result.decision == decision
    assert (result.approved_content is not None) == (decision == "allow")


@pytest.mark.parametrize(("status", "payload"), [
    (403, provider_response(1)),
    (429, provider_response(1)),
    (200, provider_response(1, Degraded=True)),
    (200, provider_response(1, DegradeReason="SYS-TimeoutOrCancel")),
    (200, provider_response(7)),
    (200, provider_response(True)),
    (200, provider_response(1, Decision={})),
    (200, {**provider_response(1), "ResponseMetadata": {"RequestId": "test", "Error": {"Code": "Denied"}}}),
    (200, {"ResponseMetadata": {"RequestId": "test"}, "Result": None}),
])
def test_holds_content_when_vendor_review_is_incomplete(status, payload):
    result = run_review(lambda request: httpx.Response(status, json=payload))
    assert result.decision == "unavailable"
    assert result.approved_content is None


def test_sends_entire_redacted_reply_and_ignores_vendor_replacement():
    content = {"text": "建议查阅校方规定。联系人邮箱为 test@example.com。", "citations.0.title": "校方说明"}

    def send(request):
        assert json.loads(request.content)["Message"] == {
            "Role": "assistant", "ContentType": 1,
            "Content": "建议查阅校方规定。联系人邮箱为 [联系方式已隐藏]。\n\n校方说明",
        }
        return httpx.Response(200, json=provider_response(4, Decision={
            "DecisionType": 4, "DecisionDetail": {"ReplaceDetail": {"Replacement": {"Content": "替换文字"}}},
        }))

    result = run_review(send, direction="output", content=content)
    assert result.decision == "block"
    assert result.approved_content is None


def test_refuses_to_send_text_the_provider_would_truncate():
    def send(request):
        pytest.fail("不能发送超过上限的内容")

    result = run_review(send, direction="output", content={"text": "课" * (MAX_TEXT_BYTES // 3 + 1)})
    assert result.decision == "unavailable"


def test_http_timeout_leaves_review_unavailable():
    def send(request):
        raise httpx.ReadTimeout("timeout", request=request)

    assert run_review(send).decision == "unavailable"
