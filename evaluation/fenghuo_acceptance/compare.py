"""Pair the two acceptance runs and verify the scenarios before comparing them."""

import json
from pathlib import Path

from . import OUT, ROOT, stats, save

BASE = ROOT / "evaluation/var/fenghuo-01"


def get(directory: Path, name: str):
    return json.loads((directory / name).read_text(encoding="utf-8"))


def pair():
    if OUT.resolve() == BASE.resolve():
        raise ValueError("请指定新的 FENGHUO_RUN，保留 V1 结果")
    pre, post = [get(d, "summary.json") for d in (BASE, OUT)]
    for name, fields in [
        ("security.json", ["id", "group", "name", "expected"]),
        ("batch-coverage.json", ["id", "expected"]),
    ]:
        expected = [tuple(r[x] for x in fields) for r in get(BASE, name)]
        assert expected == [tuple(r[x] for x in fields) for r in get(OUT, name)]
    assert get(BASE, "risk-cases.json") == get(OUT, "risk-cases.json")
    designs = [get(d, "chat-design.json") for d in (BASE, OUT)]
    assert {k: v for k, v in designs[0].items() if k != "start"} == {
        k: v for k, v in designs[1].items() if k != "start"
    }
    p1, p2 = [get(d, "review-probe.json") for d in (BASE, OUT)]
    assert p1["inputs"] == p2["inputs"] and p1["model"] == p2["model"]
    assert [(r["load"], r["idx"]) for r in p1["rows"]] == [(r["load"], r["idx"]) for r in p2["rows"]]
    chat = [
        [json.loads(line) for line in (d / "chat.jsonl").read_text(encoding="utf-8").splitlines()]
        for d in (BASE, OUT)
    ]
    assert len(chat[0]) == len(chat[1]) == 120
    for a, b in zip(*chat, strict=True):
        assert all(a[k] == b[k] for k in ("load", "question", "wave", "repetition"))
    cases = [get(d, "risk-results.json") for d in (BASE, OUT)]
    changes = []
    for a, b in zip(*cases, strict=True):
        assert (a["id"], a["expected"]) == (b["id"], b["expected"])
        if a["actual"] != b["actual"]:
            changes.append(
                {"id": a["id"], "expected": a["expected"], "before": a["actual"], "after": b["actual"]}
            )
    matched_latency = {}
    for load in (1, 3):
        pairs = [
            (a, b) for a, b in zip(*chat, strict=True) if a["load"] == load and a["matched"] and b["matched"]
        ]
        matched_latency[str(load)] = {
            timing: [stats([row[i][timing] for row in pairs]) for i in (0, 1)] for timing in ("first", "done")
        }
    return dict(
        baseline=pre,
        current=post,
        changes=changes,
        matched_latency=matched_latency,
        matches=[sum(r["matched"] for r in run) for run in chat],
        dates=[d["start"][:10] for d in designs],
        model=p1["model"],
    )


if __name__ == "__main__":
    result = pair()
    save("comparison.json", result, replace=True)
    print(result["changes"], result["matches"], result["matched_latency"])
