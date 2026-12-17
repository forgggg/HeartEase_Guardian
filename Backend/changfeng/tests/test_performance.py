import asyncio
import json
import logging

import httpx
import pytest

from Backend.moderation.ollama import OllamaReviewer
from Backend.moderation.review import SemanticRequest
from Backend.performance import current, measure_turn, model_call, record_step
from Backend.text_model import TextModelClient, TextModelSettings


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("schema", [None, {"type": "object", "required": ["t1"]}])
def test_text_model_protocol_and_numeric_metrics_only(native, schema, caplog):
    caplog.set_level(logging.INFO)

    async def run():
        settings = TextModelSettings(
            _env_file=None, base_url="http://example.test/v1", model="qwen3.6:35b",
            api_key="secret-test-value", reasoning_effort="none",
        )
        client = TextModelClient(settings, timeout=1, stage="reply", ollama_num_ctx=32768 if native else None)

        async def post(url, **kwargs):
            body = kwargs["json"]
            message = {"content": '{"summary":"private-text"}'}
            if native:
                assert url == "http://example.test/api/chat"
                assert body["options"] == {"num_ctx": 32768, "num_predict": 800, "temperature": 0}
                assert body["format"] == (schema or "json") and body["think"] is False
                result = {
                    "model": settings.model, "done": True, "done_reason": "stop", "message": message,
                    "prompt_eval_count": 22, "eval_count": 5, "load_duration": 123456789,
                    "prompt_eval_duration": 2000000, "eval_duration": 3000000,
                    "total_duration": 155000000, "queue_duration": -1,
                }
            else:
                assert url == "http://example.test/v1/chat/completions"
                assert "format" not in body
                assert body["response_format"] == {"type": "json_object"} and body["reasoning_effort"] == "none"
                result = {
                    "usage": {"prompt_tokens": 22, "completion_tokens": 5, "extra": "private-text"},
                    "choices": [{"message": message, "finish_reason": "stop"}],
                }
            return httpx.Response(200, json=result, request=httpx.Request("POST", url))

        client.client.post = post
        try:
            with measure_turn("test") as perf:
                answer = await client.complete_json(
                    [{"role": "user", "content": "张晨"}], max_tokens=800, ollama_schema=schema,
                )
                assert "private-text" in answer
                call, = perf.calls
                assert call["stage"] == "reply" and call["outcome"] == "ok"
                assert call["input_tokens"] == 22 and call["output_tokens"] == 5
                assert "queue_ms" not in call
                if native:
                    assert call["load_ms"] == 123.457 and call["server_ms"] == 155
                    assert call["prompt_ms"] == 2 and call["generation_ms"] == 3
                else:
                    assert "load_ms" not in call
                perf.status = "answered"
        finally:
            await client.aclose()

    asyncio.run(run())
    logs = [rec.getMessage() for rec in caplog.records if rec.getMessage().startswith("chat_perf ")]
    assert len(logs) == 1 and json.loads(logs[0].split(" ", 1)[1])["model_calls"] == 1
    assert all(s not in logs[0] for s in ("张晨", "private-text", "secret-test-value"))


def test_context_limit_never_silently_truncates_and_invalid_ollama_responses_fail():
    async def run():
        settings = TextModelSettings(_env_file=None, base_url="http://example.test", model="test", reasoning_effort="none")
        client = TextModelClient(settings, timeout=1, ollama_num_ctx=4096)

        async def post(url, **kwargs):
            return httpx.Response(200, json={
                "model": "test", "done": True, "done_reason": "length", "message": {"content": "{}"},
            }, request=httpx.Request("POST", url))

        client.client.post = post
        try:
            with measure_turn("test") as perf:
                with pytest.raises(ValueError, match="拒绝截断"):
                    await client.complete_json([{"role": "user", "content": "课" * 2000}], max_tokens=800)
                assert not perf.calls
                with pytest.raises(ValueError, match="未正常结束"):
                    await client.complete_json([{"role": "user", "content": "短问题"}], max_tokens=800)
                assert perf.calls[0]["outcome"] == "error"
        finally:
            await client.aclose()

    asyncio.run(run())


def test_guard_metrics_do_not_change_verdict():
    async def run():
        reviewer = OllamaReviewer(
            base_url="http://ollama.test", model="guard", timeout=1,
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json={
                "model": "guard", "done": True, "done_reason": "stop",
                "response": "Safety: Unsafe\nCategories: PII", "total_duration": 2500000,
            })),
        )
        try:
            with measure_turn("test") as perf:
                result = await reviewer(SemanticRequest("input", {"message": "示例"}, {}))
                assert result.verdict == "risk"
                call, = perf.calls
                assert call["stage"] == "input_review" and call["server_ms"] == 2.5
        finally:
            await reviewer.aclose()

    asyncio.run(run())


def test_concurrent_requests_and_timeouts_keep_isolated_traces():
    async def task(stage):
        with measure_turn(stage) as perf:
            record_step("intent_model", "running")
            with pytest.raises(TimeoutError):
                with model_call(stage, "test"):
                    await asyncio.sleep(0)
                    raise TimeoutError
        assert current.get() is None
        call, = perf.calls
        assert call["stage"] == stage and call["outcome"] == "timeout"
        assert perf.steps["intent_model"]["state"] == "unavailable"

    async def run():
        await asyncio.gather(task("intent"), task("reply"))

    asyncio.run(run())
