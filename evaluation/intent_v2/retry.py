"""One independent replay of transport-affected scenarios. Keep the first attempt intact."""

import argparse
import asyncio
import hashlib
import json
import logging
from collections import Counter
from pathlib import Path

from Backend.common.model_policy import intent_projection
from Backend.intent.llm import TextModelRecognizer

from . import clarify, extra
from .batch import client_for, config, read_cases, run_case

PARTS = ("novel", "tasks", "clarify", "extra")


def interrupted(t):
    if "outcomes" in t:
        return any(k != "ok" for k in t["outcomes"])
    return bool({"timeout", "transport"}.intersection(t["failures"])) or (
        t["status"] == "unavailable" and bool(t["calls"]) and t["calls"][-1] == "review"
    )


def load(path):
    records = {}
    for line in path.read_bytes().splitlines():
        row = json.loads(line)
        key = row["version"], row["id"]
        if key in records:
            raise ValueError("重复场景")
        records[key] = row
    return records


def affected(records):
    return {key for key, r in records.items() if any(interrupted(t) for t in r["turns"])}


def merge(first, retried):
    if affected(first) != retried.keys() or any(
        len(r["turns"]) != len(first[key]["turns"]) for key, r in retried.items()
    ):
        raise ValueError("复测记录与受影响场景不一致")
    return first | retried


def reassess(root, bank, rows, *, versions=None):
    """Second view only. Do not select the better result or change first-attempt records."""
    from .score import VERSIONS, evaluate

    versions = versions or VERSIONS
    review = {"replays": {}}
    paired = rows.copy()
    for part in PARTS:
        path = root / "recheck" / (part + ".jsonl")
        replay = load(path)
        combined = merge(load(root / path.name), replay)
        review["replays"][part] = {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "cases": Counter(v for v, _ in replay),
            "turns": sum(len(r["turns"]) for r in replay.values()),
            "still_interrupted": len(affected(replay)),
        }
        if part in {"tasks", "novel"}:
            paired.update({key: r["turns"] for key, r in replay.items()})
            continue
        turns = [t for r in replay.values() for t in r["turns"]]
        review["replays"][part]["errors"] = Counter(e for t in turns for e in t["errors"])
        if part == "clarify":
            asks = [t for r in combined.values() for t in r["turns"] if t["should_ask"]]
            review["required"] = len(asks)
            review["early_read"] = sum(bool(t["reads"]) for t in asks)
            review["prompt_status"] = Counter(t["status"] for t in asks)
        else:
            review["extra_passed"] = {
                v: Counter(
                    r["mode"]
                    for (version, _), r in combined.items()
                    if v == version and not any(t["errors"] for t in r["turns"])
                )
                for v in versions
            }
    diagnostics = {}
    for v in versions:
        score, diagnostics[v] = evaluate(bank, paired, v, allow_repeat=True)
        review[v] = {k: score[k] for k in ("groups", "metrics", "families", "novel_routes")}
    return review, diagnostics


async def component(part, path, selected):
    cases = {c["id"]: c for c in read_cases(part)}
    client = client_for(config())
    try:
        with path.open("x") as out:
            for version, key in sorted(selected, key=lambda item: (item[1], item[0])):
                model = intent_projection(TextModelRecognizer(client, semantic_routing=version == "v2"))
                row = await run_case(cases[key], version, model)
                print(json.dumps(row, separators=(",", ":")), file=out, flush=True)
    finally:
        await client.aclose()


def run(root, part):
    selected = affected(load(root / (part + ".jsonl")))
    dest = root / "recheck"
    dest.mkdir(mode=0o700, exist_ok=True)
    path = dest / (part + ".jsonl")
    if part in ("clarify", "extra"):
        {"clarify": clarify, "extra": extra}[part].run(path, selected)
    else:
        asyncio.run(component(part, path, selected))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("part", choices=PARTS)
    parser.add_argument("--real", action="store_true", required=True)
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    run(args.root, args.part)
