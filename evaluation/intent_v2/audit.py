"""Diagnostic replay only. Never change the recorded first attempt."""

import argparse
import asyncio
import json
import logging
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from Backend.common.model_policy import intent_projection
from Backend.intent import service
from Backend.intent.diagnostics import Failure, Rejected
from Backend.intent.llm import TextModelRecognizer

from .batch import client_for, config, names, read_cases, run_case
from .score import compare, expected


def choose(root):
    rows = {
        r["id"]: r["turns"][0]
        for r in map(json.loads, (root / "novel.jsonl").read_text().splitlines())
        if r["version"] == "v2"
    }
    seen = Counter()
    selected = []
    for case in read_cases("novel"):
        if case["group"] != "oral":
            continue
        row = rows[case["id"]]
        if not row["failures"] or not compare(case, 0, row):
            continue
        key = (case["turns"][0]["expect"].split("/")[0], row["failures"][0])
        if seen[key] < 2:
            selected.append(case)
            seen[key] += 1
    return rows, selected


async def replay(root):
    rows, selected = choose(root)
    client = client_for(config())
    model = TextModelRecognizer(client, semantic_routing=True)
    original = service.validate_proposal
    literal_fields = service.validate_model_fields

    def validate_literals(candidate, text):
        try:
            return literal_fields(candidate, text)
        except Rejected:
            diag["rejected_at"] = "literal_fields"
            diag["ungrounded"] = sorted(k for k, v in candidate.fields.items() if v not in text)
            raise

    def validate(candidate, text):
        try:
            return original(candidate, text)
        except Rejected as e:
            is_metric = candidate.intent == "academic_review" and e.reason == Failure.FIELD
            diag["rejected_at"] = "metric_evidence" if is_metric else "proposal"
            raise

    async def observe(text, ctx):
        r = await model(text, ctx)
        diag["candidate"] = r.status
        if len(r.tasks) == 1:
            t = r.tasks[0]
            diag["domain"] = t.intent == goal["intent"]
            diag["field"] = bool(t.query and sorted(t.query.requested_fields) == goal["fields"])
            diag["name"] = t.fields.get("student_name") == person
        return r

    try:
        with (
            patch.object(service, "validate_proposal", validate),
            patch.object(service, "validate_model_fields", validate_literals),
            (root / "audit.jsonl").open("x") as out,
        ):
            for c in selected:
                (person,) = names(c)
                goal = expected(c["turns"][0]["expect"], [person])
                diag = {"id": c["id"], "first": rows[c["id"]]["failures"][0], "expected": goal["fields"][0]}
                r = await run_case(c, "v2", intent_projection(observe))
                diag["retry"] = r["turns"][0]["failures"]
                diag["pass"] = not compare(c, 0, r["turns"][0])
                print(json.dumps(diag), file=out, flush=True)
    finally:
        await client.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--real", action="store_true", required=True)
    logging.disable(logging.CRITICAL)
    asyncio.run(replay(parser.parse_args().root))
