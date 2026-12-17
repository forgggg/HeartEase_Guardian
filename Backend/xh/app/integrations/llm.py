import json
from collections.abc import Iterable, Iterator

import httpx

from app.config import Settings


def _event_data(lines: Iterable[str]) -> Iterator[str]:
    fields: list[str] = []
    for line in lines:
        if line.startswith("data:"):
            fields.append(line[5:].removeprefix(" "))
        elif not line and fields:
            yield "\n".join(fields)
            fields.clear()


def stream_chat_content(
    client: httpx.Client,
    settings: Settings,
    messages: list[dict[str, str]],
    *,
    temperature: float,
    max_tokens: int | None = None,
) -> str:
    """Collect a complete chat response for the caller's JSON validation."""
    payload = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": temperature,
        "response_format": {"type": "json_object"},
        "stream": True,
    }
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens

    fragments: list[str] = []
    finish_reason = None
    with client.stream(
        "POST",
        settings.llm_base_url.rstrip("/") + "/chat/completions",
        headers={"Authorization": f"Bearer {settings.llm_api_key}", "Accept": "text/event-stream"},
        json=payload,
    ) as response:
        response.raise_for_status()
        for data in _event_data(response.iter_lines()):
            if data == "[DONE]":
                break
            packet = json.loads(data)
            if not isinstance(packet, dict) or packet.get("error"):
                raise ValueError("模型流式响应出错")
            choices = packet.get("choices", [])
            if not choices:
                continue
            choice = choices[0]
            if not isinstance(choice, dict):
                raise ValueError("模型流式选项格式无效")
            delta = choice.get("delta") or {}
            if not isinstance(delta, dict):
                raise ValueError("模型流式增量格式无效")
            fragment = delta.get("content")
            if fragment is not None:
                fragments.append(fragment)
            finish_reason = choice.get("finish_reason") or finish_reason

    if finish_reason != "stop":
        raise ValueError("模型响应未正常结束")
    return "".join(fragments)
