"""Score the frozen run and keep detailed evidence separate from presentation graphics."""

import csv
import json
from collections import Counter
from . import OUT, save, read, stats

ACCESS = read("security.json")
RISK = read("risk-results.json")
DESIGN = read("chat-design.json")
CHAT = [json.loads(line) for line in (OUT / "chat.jsonl").read_text().splitlines()]
PROBE = read("review-probe.json")
BATCH = read("batch-coverage.json")
GRADES = ["low", "medium", "high", "critical", "unknown"]


def confusion(rows, positive):
    known = [r for r in rows if r["expected"] != "unknown"]
    yes = [r for r in known if r["expected"] in positive]
    no = [r for r in known if r["expected"] not in positive]
    tp = sum(x["actual"] in positive for x in yes)
    fp = sum(x["actual"] in positive for x in no)
    abstain_neg = sum(x["actual"] == "unknown" for x in no)
    return dict(
        n=len(known),
        positive=len(yes),
        negative=len(no),
        tp=tp,
        fn=len(yes) - tp,
        tn=len(no) - fp - abstain_neg,
        fp=fp,
        abstain_negative=abstain_neg,
    )


def counts(rows, key):
    return dict(total=len(rows), passed=sum(r[key] for r in rows))


def summary():
    assert {i["id"]: i["expected"] for i in read("risk-cases.json")} == {i["id"]: i["expected"] for i in RISK}
    assert len(RISK) == len(read("risk-cases.json"))
    assert all(r["actual"] in GRADES for r in RISK)
    assert Counter((x["load"], x["question"]) for x in CHAT) == Counter(
        {
            (load, q): DESIGN["repeats"]
            for load in DESIGN["loads"]
            for q in range(1, len(DESIGN["questions"]) + 1)
        }
    )
    result = dict(
        alert=confusion(RISK, ["medium", "high", "critical"]),
        high=confusion(RISK, ["high", "critical"]),
        grades=counts(RISK, "exact"),
        security=counts(ACCESS, "passed"),
        deferred=counts([r for r in RISK if r["expected"] == "unknown"], "exact"),
        levels=counts([r for r in RISK if r["expected"] != "unknown"], "exact"),
        batch=dict(total=len(BATCH), passed=sum(r["expected"] == r["actual"] for r in BATCH)),
        errors=[r["id"] for r in RISK if not r["exact"]],
        matrix={},
        group={},
        latency_ms={},
        chat={},
        probe=[],
        access={},
    )
    for level in GRADES:
        rows = [r for r in RISK if r["expected"] == level]
        if rows:
            result["matrix"][level] = Counter(r["actual"] for r in rows)
    for group in ("学期", "延毕", "综合"):
        rows = [r for r in RISK if r["group"] == group]
        result["group"][group] = counts(rows, "exact")
        if group != "综合":
            result["latency_ms"][group] = stats([r["ms"] for r in rows])
    result["latency_ms"]["百人"] = stats(read("screen.json")["times"])
    for group in dict.fromkeys(r["group"] for r in ACCESS):
        result["access"][group] = counts([r for r in ACCESS if r["group"] == group], "passed")
    for load in DESIGN["loads"]:
        rows = [r for r in CHAT if r["load"] == load]
        ok = [r for r in rows if r["matched"]]
        result["chat"][str(load)] = dict(
            **counts(rows, "matched"),
            status=Counter(x["status"] for x in rows),
            first=stats([r["first"] for r in ok]),
            done=stats([r["done"] for r in ok]),
            all_done=stats([r["done"] for r in rows]),
            unmatched=[
                dict(q=r["question"], round=r["repetition"], status=r["status"])
                for r in rows
                if not r["matched"]
            ],
        )
    for i, q in enumerate(PROBE["inputs"]):
        rows = [r for r in PROBE["rows"] if r["idx"] == i]
        result["probe"].append(
            dict(
                question=q,
                total=len(rows),
                passed=sum(r["status"] == "allow" for r in rows),
                reasons=Counter(r["reason"] for r in rows),
            )
        )
    return result


def export(name, headers, rows):
    with (OUT / (name + ".csv")).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers.split())
        writer.writerows(rows)


if __name__ == "__main__":
    s = summary()
    save("summary.json", s, replace=True)
    export(
        "风险逐例",
        "编号 类型 场景 预期 实际 一致 计算毫秒 说明",
        (
            (r["id"], r["group"], r["name"], r["expected"], r["actual"], r["exact"], r["ms"], r["explanation"])
            for r in RISK
        ),
    )
    export(
        "聊天耗时",
        "并发 轮次 波次 题号 问题 首字毫秒 结束毫秒 状态 关键证据一致",
        (
            (
                r["load"],
                r["repetition"],
                r["wave"],
                r["question"],
                DESIGN["questions"][r["question"] - 1][0],
                r["first"],
                r["done"],
                r["status"],
                r["matched"],
            )
            for r in CHAT
        ),
    )
    export(
        "权限检查",
        "编号 场景 检查项 预期响应码 实际响应码 业务断言通过",
        ((r["id"], r["group"], r["name"], r["expected"], r["actual"], r["passed"]) for r in ACCESS),
    )
    print(s)
