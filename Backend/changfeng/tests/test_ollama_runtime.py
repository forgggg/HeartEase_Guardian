import asyncio
import logging
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from Backend.changfeng.main import Settings, create_app
from Backend.performance import measure_turn
from Backend.text_model import TextModelClient, TextModelSettings


def app_settings(tmp_path, keep_alive):
    return Settings(
        _env_file=None, intent_preview=True, db_path=tmp_path / "test.sqlite3",
        dev_tokens={"preview_teacher": "test-only"}, review_provider="ollama",
        review_ollama_base_url="http://review.test", review_ollama_model="guard",
        intent_model_enabled=True, reply_model_enabled=True, text_model="test-model",
        text_model_reasoning_effort="none", ollama_text_num_ctx=32768,
        ollama_keep_alive_seconds=keep_alive,
    )


@pytest.mark.parametrize("seconds", [0, 900])
def test_startup_preloads_only_once_per_model_and_no_chat_data(tmp_path, monkeypatch, seconds):
    monkeypatch.setenv("LLM_BASE_URL", "http://text.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-only")
    calls = []

    async def send(client, url, *, json, timeout):
        calls.append((str(client.base_url.join(url)), json))
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "done": True, "done_reason": "load", "model": json["model"],
        })

    monkeypatch.setattr(httpx.AsyncClient, "post", send)
    with TestClient(create_app(app_settings(tmp_path, seconds))):
        pass
    if not seconds:
        assert not calls
        return
    assert len(calls) == 2
    base = dict(stream=False, keep_alive=900, options={"num_ctx": 32768})
    assert dict(calls) == {
        "http://text.test/api/chat": dict(base, model="test-model", messages=[]),
        "http://review.test/api/generate": dict(base, model="guard", prompt=""),
    }


@pytest.mark.parametrize("failure", ["timeout", "mismatch", "malformed", "server_error"])
def test_failed_preload_does_not_block_normal_inference_or_count_as_a_chat_call(failure, caplog):
    async def run():
        client = TextModelClient(
            TextModelSettings(_env_file=None, base_url="http://text.test/v1", model="test-model",
                              reasoning_effort="none"),
            timeout=2, ollama_num_ctx=32768, ollama_keep_alive=900,
        )

        async def send(url, *, json, **kwargs):
            req = httpx.Request("POST", url)
            if not json["messages"]:
                if failure == "timeout":
                    raise httpx.ReadTimeout("private-error")
                if failure == "malformed":
                    return httpx.Response(200, request=req, text="private-error")
                if failure == "server_error":
                    return httpx.Response(503, request=req)
                return httpx.Response(200, request=req, json={
                    "done": True, "done_reason": "load", "model": "wrong",
                })
            assert json["keep_alive"] == 900
            return httpx.Response(200, request=req, json={
                "done": True, "done_reason": "stop", "model": "test-model", "message": {"content": "{}"},
            })

        client.client.post = send
        try:
            with measure_turn("test") as perf:
                await client.warmup()
                assert not perf.calls
                assert await client.complete_json([{"role": "user", "content": "测试"}], max_tokens=100) == "{}"
                assert len(perf.calls) == 1
        finally:
            await client.aclose()

    caplog.set_level(logging.WARNING)
    asyncio.run(run())
    assert "status=failed" in caplog.text
    assert "private-error" not in caplog.text


def test_openai_compatible_host_never_receives_native_preload_or_keep_alive():
    async def run():
        client = TextModelClient(
            TextModelSettings(_env_file=None, base_url="http://text.test/v1", model="test"),
            timeout=2, ollama_keep_alive=900,
        )
        send = AsyncMock(return_value=httpx.Response(
            200, request=httpx.Request("POST", client.url),
            json={"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]},
        ))
        client.client.post = send
        try:
            await client.warmup()
            send.assert_not_awaited()
            await client.complete_json([{"role": "user", "content": "测试"}], max_tokens=100)
            assert "keep_alive" not in send.await_args.kwargs["json"]
        finally:
            await client.aclose()

    asyncio.run(run())
