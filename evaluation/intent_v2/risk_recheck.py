"""Recheck all graduation risk questions, independently of previous failures."""
import argparse
import asyncio
import json
import logging
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from Backend.common.main import create_app
from Backend.common.model_policy import intent_projection
from Backend.intent.llm import TextModelRecognizer

from .batch import client_for, config, read_cases, run_case
from .local import login, services, session
from .score import compare
from .service import instrument, safe_row, send


async def check_components(out):
    cases = [c for c in read_cases("novel") if c["turns"][0]["expect"].startswith("risk/")]
    client = client_for(config())
    try:
        model = intent_projection(TextModelRecognizer(client, semantic_routing=True))
        for case in cases:
            row = await run_case(case, "v2", model)
            errors = compare(case, 0, row["turns"][0])
            row["errors"] = sorted(errors)
            print(json.dumps(row), file=out, flush=True)
    finally:
        await client.aclose()


def check_delivery(out):
    with services() as isolated:
        cfg = isolated("v2")
        with TestClient(create_app(cfg)) as client, instrument() as state:
            login(client, cfg)
            for index, message in enumerate((
                "张晨毕业时间会被往后拖吗？",
                "张晨按期拿毕业证有啥风险？",
                "张晨照这个情况毕业悬不悬？",
            )):
                payload = {"message": message, "client_message_id": uuid.uuid4().hex}
                body = send(client, cfg, state, "risk_check", session(client), payload)
                row = safe_row(state)
                row["id"] = f"coverage-{index}"
                row["passed"] = bool(
                    row["status"] in {"answered", "partial"} and row.get("fields") == [["risk"]]
                    and row.get("targets") == ["fenghuo"] and set(row["reads"]) - {"resolve"}
                    and ("毕业" in body or "延毕" in body) and not row["errors"]
                )
                print(json.dumps(row), file=out, flush=True)
                state.clear()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--real", action="store_true", required=True)
    logging.disable(logging.CRITICAL)
    args = parser.parse_args()
    with args.path.open("x") as out:
        asyncio.run(check_components(out))
        check_delivery(out)
