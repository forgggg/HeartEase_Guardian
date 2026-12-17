"""Opt-in, bounded Ollama preloading. Never send a chat turn or change host settings."""

import asyncio
import logging
from time import monotonic
from typing import Literal

import httpx

logger = logging.getLogger("uvicorn.error.changfeng.ollama")
PRELOAD_TIMEOUT = 20.0


async def preload(
    http: httpx.AsyncClient, url: str, model: str, num_ctx: int, keep_alive: int,
    *, kind: Literal["text", "guard"],
) -> None:
    """Use the serving client's host, credentials and context size. Failure only delays the first request."""
    payload = {
        "model": model, "stream": False, "keep_alive": keep_alive,
        "options": {"num_ctx": num_ctx},
        **({"messages": []} if kind == "text" else {"prompt": ""}),
    }
    start = monotonic()
    try:
        response = await asyncio.wait_for(
            http.post(url, json=payload, timeout=PRELOAD_TIMEOUT), timeout=PRELOAD_TIMEOUT,
        )
        response.raise_for_status()
        body = response.json()
        if body.get("model") != model or body.get("done") is not True or body.get("done_reason") != "load":
            raise ValueError("预加载响应无效")
    except (httpx.HTTPError, TimeoutError, ValueError, AttributeError) as exc:
        logger.warning("ollama_preload kind=%s status=failed error=%s elapsed_ms=%d",
                       kind, type(exc).__name__, round(1000 * (monotonic() - start)))
    else:
        logger.info("ollama_preload kind=%s status=ready elapsed_ms=%d",
                    kind, round(1000 * (monotonic() - start)))
