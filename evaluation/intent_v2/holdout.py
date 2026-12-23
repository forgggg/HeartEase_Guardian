"""One V2-only holdout. Inputs and per-turn observations stay in the private bank."""

import argparse
import asyncio
import hashlib
import json
import logging
import re
import uuid
from collections import Counter

from fastapi.testclient import TestClient

from Backend.common.main import create_app
from Backend.common.model_policy import intent_projection
from Backend.intent.llm import TextModelRecognizer

from .batch import BANK, client_for, config, run_case
from .local import login, services, session
from .score import compare, latency
from .service import NON_EXECUTION, instrument, safe_row, send

FROZEN = "f5349979e14b1a2404f3324d05e43cf0501242951a9b7e11e7861162faca1fa1"
SIZES = {"single": 100, "multi": 10, "follow": 10, "filter": 20}
ROOT = BANK.with_name("iv2-20261223-postfix")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cases():
    path = ROOT / "unseen.jsonl"
    if digest(path) != FROZEN:
        raise ValueError("新增保留集指纹不一致")
    items = [json.loads(line) for line in path.read_bytes().splitlines()]
    if Counter(c["group"] for c in items) != SIZES or len({c["id"] for c in items}) != len(items):
        raise ValueError("新增保留集编号或分组异常")
    return items


async def components(items, out):
    client = client_for(config())
    try:
        model = intent_projection(TextModelRecognizer(client, semantic_routing=True))
        for case in items:
            if case["group"] != "filter":
                row = await run_case(case, "v2", model)
                print(json.dumps(row), file=out, flush=True)
    finally:
        await client.aclose()


def filters(items, out):
    with services() as isolated:
        cfg = isolated("v2")
        with TestClient(create_app(cfg)) as client, instrument() as state:
            login(client, cfg)
            for case in items:
                if case["group"] != "filter":
                    continue
                turn, = case["turns"]
                payload = {"message": turn["text"], "client_message_id": uuid.uuid4().hex}
                text = send(client, cfg, state, "filter", session(client), payload)
                row = safe_row(state)
                row["visible"] = len(re.findall(r"(?m)^\d+\. ", text))
                print(json.dumps({"version": "v2", "id": case["id"], "turns": [row]}), file=out, flush=True)
                state.clear()


def inspect_filter(t):
    errors = set(t["errors"])
    if t["reads"] or t["visible"] or t["id_count"]:
        errors.add("filter_lost")
    if t["status"] not in NON_EXECUTION:
        errors.add("unexpected_status")
    return errors


def summarize(items, path, destination):
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    observed = {r["id"]: r["turns"] for r in rows}
    if (len(observed) != len(rows) or any(r["version"] != "v2" for r in rows)
            or set(observed) != {c["id"] for c in items}):
        raise ValueError("新增保留集观测缺失、重复或错版")
    result = {"sha256": FROZEN, "observations": digest(path), "groups": {}}
    scores = {}
    for group, size in SIZES.items():
        turns = []
        failures = Counter()
        count = 0
        for case in items:
            if case["group"] != group:
                continue
            batch = observed[case["id"]]
            if len(batch) != len(case["turns"]):
                raise ValueError("新增保留集轮次不完整")
            turns.extend(batch)
            errors = set()
            for i, t in enumerate(batch):
                errors.update(inspect_filter(t) if group == "filter" else compare(case, i, t))
            scores[case["id"]] = sorted(errors)
            failures.update(errors)
            count += not errors
        result["groups"][group] = {
            "passed": count,
            "n": size,
            "turns": len(turns),
            "errors": failures,
            "ms": latency([t["ms"] for t in turns]),
            "failures": Counter(k for t in turns for k in t["failures"]),
        }
        if group == "filter":
            result["groups"][group].update(
                statuses=Counter(t["status"] for t in turns),
                calls=Counter(k for t in turns for k in t["calls"]),
                reads=Counter(k for t in turns for k in t["reads"]),
                visible=sum(t["visible"] for t in turns),
            )
        else:
            result["groups"][group].update(
                calls=sum(t["calls"] for t in turns),
                outcomes=Counter(k for t in turns for k in t["outcomes"]),
                rules=Counter(t["rule"] for t in turns),
            )
    with (destination / "holdout.json").open("x") as out:
        print(json.dumps(result, sort_keys=True, indent=2), file=out)
    with (destination / "holdout.tsv").open("x") as out:
        print("case_id\tgroup\terrors", file=out)
        for c in items:
            print(c["id"], c["group"], ",".join(scores[c["id"]]) or "pass", sep="\t", file=out)


if __name__ == "__main__":
    from pathlib import Path

    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--real", action="store_true")
    mode.add_argument("--score", type=Path)
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    data = cases()
    if args.real:
        with args.path.open("x") as stream:
            asyncio.run(components(data, stream))
            filters(data, stream)
    else:
        summarize(data, args.path, args.score)
