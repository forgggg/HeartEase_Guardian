"""Repeat only the guard, with and without explicit adviser scope. No retries in product."""

import asyncio
import secrets
from collections import Counter

from Backend.changfeng.main import (
    Settings,
    configure_ollama,
    ContentReviewer,
    LocalReviewDetector,
    ReviewRequest,
)
from . import save, read


async def run():
    cfg = Settings()
    assert cfg.review_provider == "ollama"
    provider = configure_ollama(cfg)
    reviewer = ContentReviewer(
        LocalReviewDetector.from_file(), provider, cfg.review_timeout_seconds
    )
    variants = [read("chat-design.json")["questions"][11][0], "我带的学生中，哪些学生连续挂科？"]

    async def one(load, idx):
        result = await reviewer.review(
            ReviewRequest(secrets.token_hex(16), "input", {"message": variants[idx]})
        )
        return dict(load=load, idx=idx, status=result.decision, reason=result.reason_code)

    rows = []
    try:
        for lap in range(4):
            for load in [1, 3] if lap % 2 else [3, 1]:
                for idx in [0, 1] if lap < 2 else [1, 0]:
                    for _ in range(3 // load):
                        rows.extend(await asyncio.gather(*(one(load, idx) for _ in range(load))))
    finally:
        await provider.aclose()
    print(cfg.review_ollama_model, Counter((r["load"], r["idx"], r["reason"]) for r in rows))
    save("review-probe.json", dict(model=cfg.review_ollama_model, inputs=variants, rows=rows))


if __name__ == "__main__":
    asyncio.run(run())
