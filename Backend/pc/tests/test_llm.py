import json

import httpx
import pytest
from langchain_openai import ChatOpenAI

from app import llm
from app.config import Settings


@pytest.mark.parametrize("finish_reason", ["stop", "length", None])
def test_complete_json_checks_stream_completion(monkeypatch, finish_reason):
    current = Settings(
        llm_api_key="test-key", llm_base_url="http://model.example/v1", llm_model="test-model",
    )
    monkeypatch.setattr(llm, "settings", lambda: current)

    def reply(request):
        assert request.url.path == "/v1/chat/completions"
        assert json.loads(request.content)["stream"] is True
        choices = [
            {"delta": {"role": "assistant", "content": '{"sta'}},
            {"delta": {"content": 'tus":"ok"}'}},
            {"delta": {}, "finish_reason": finish_reason},
        ]
        events = [
            {"id": "test", "model": "test-model", "choices": [{"index": 0, **choice}]}
            for choice in choices
        ]
        stream = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
        return httpx.Response(
            200, text=stream + "data: [DONE]\n\n", headers={"Content-Type": "text/event-stream"},
        )

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        monkeypatch.setattr(
            "langchain_openai.ChatOpenAI", lambda **kwargs: ChatOpenAI(http_client=client, **kwargs),
        )
        result = llm.complete_json("Return JSON.", "Check status.", {"status": "fallback"})

    if finish_reason == "stop":
        assert result == {"status": "ok"}
    else:
        assert result["status"] == "fallback"
        assert "模型响应未正常结束" in result["_error"]
