"""Shared client for the configured OpenAI-compatible text model."""

import asyncio
import json
from pathlib import Path
from typing import Literal

import httpx
from pydantic import AnyHttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from .ollama_runtime import preload
from .performance import model_call, read_usage


class TextModelSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="LLM_", env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8", extra="ignore",
    )

    base_url: AnyHttpUrl
    model: str
    api_key: SecretStr = SecretStr("")
    reasoning_effort: Literal["none", "low", "medium", "high"] | None = None


class TextModelClient:
    def __init__(
        self, settings: TextModelSettings, timeout: float, *,
        stage: Literal["intent", "reply", "judge"] = "intent", ollama_num_ctx: int | None = None,
        ollama_keep_alive: int = 0,
    ) -> None:
        self.stage = stage
        self.ollama_num_ctx = ollama_num_ctx
        self.ollama_keep_alive = ollama_keep_alive
        base = str(settings.base_url).rstrip("/")
        self.url = base + "/chat/completions"
        if ollama_num_ctx is not None:
            # Opt in only for the configured Ollama host. Never forward credentials to a new host.
            self.url = base.removesuffix("/v1") + "/api/chat"
            if settings.reasoning_effort != "none" and not (
                    stage == "judge" and settings.model.startswith("gpt-oss:")
                    and settings.reasoning_effort == "low"):
                raise ValueError("Ollama 本地联调请设置 CHANGFENG_TEXT_MODEL_REASONING_EFFORT=none")
        self.model = settings.model
        self.reasoning_effort = settings.reasoning_effort or ("low" if self.model.startswith("gpt-oss:") else None)
        self.timeout = timeout
        key = settings.api_key.get_secret_value()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        self.client = httpx.AsyncClient(headers=headers, timeout=timeout, trust_env=False)

    async def warmup(self) -> None:
        if self.ollama_num_ctx is not None and self.ollama_keep_alive > 0:
            await preload(self.client, self.url, self.model, self.ollama_num_ctx,
                          self.ollama_keep_alive, kind="text")

    async def complete_json(
        self, messages: list[dict[str, str]], *, max_tokens: int, ollama_schema: dict | None = None,
    ) -> str:
        payload = {"model": self.model, "messages": messages, "stream": False}
        if self.ollama_num_ctx is not None:
            # Conservative byte bound for Qwen's byte-based tokenizer, plus template overhead.
            if len(json.dumps(messages, ensure_ascii=False).encode()) + max_tokens + 512 > self.ollama_num_ctx:
                raise ValueError("文本模型输入超出联调窗口，拒绝截断")
            payload.update(format=ollama_schema or "json", think="low" if self.reasoning_effort == "low" else False, options={
                "temperature": 0, "num_predict": max_tokens, "num_ctx": self.ollama_num_ctx,
            })
            if self.ollama_keep_alive > 0:
                payload["keep_alive"] = self.ollama_keep_alive
        else:
            payload.update(temperature=0, response_format={"type": "json_object"}, max_tokens=max_tokens)
            if self.reasoning_effort is not None:
                payload["reasoning_effort"] = self.reasoning_effort
        with model_call(self.stage, self.model) as call:
            response = await asyncio.wait_for(self.client.post(self.url, json=payload), timeout=self.timeout)
            response.raise_for_status()
            data = response.json()
            read_usage(call, data)
            if self.ollama_num_ctx is not None:
                call["num_ctx"] = self.ollama_num_ctx
                if data.get("model") != self.model or data.get("done") is not True or data.get("done_reason") != "stop":
                    raise ValueError("Ollama 响应模型不匹配或未正常结束")
                choice = data
            else:
                if self.stage == "judge" and data.get("model") != self.model:
                    raise ValueError("评测裁判模型不匹配")
                choice = data["choices"][0]
                if choice.get("finish_reason") != "stop":
                    raise ValueError("文本模型响应未正常结束")
            content = choice["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("文本模型响应缺少正文")
            return content

    async def aclose(self) -> None:
        await self.client.aclose()
