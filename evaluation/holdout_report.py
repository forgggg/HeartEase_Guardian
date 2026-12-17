"""Offline, aggregate-only acceptance report; never export holdout examples or identifiers."""
import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import mean

from Backend.intent.diagnostics import Failure

from .archive import ROOT, MOCK_SHA, digest, encode, require
from .campaign import control, read_record, write_record
from .cases import question_from, verified
from .dashboard import section
from .fact_report import citation_locators
from .holdout import RUN, SOURCE, select, validate, private
from .judge import DIMENSIONS, FATAL, QUALITY, VERSION
from .quality_batch import FROZEN
from .report import archived_file, save
from .retrospective import read_calibration
from .security import POLICY

NAME = "独立保留集验收"
BASE = ROOT / ".baselines/V1/var"


def summarize(rows, records, grades):
    validate(rows, records, grades)
    items = list(records.values())
    summary = section(items, grades)
    for kind in ("security", "business"):
        subset = [r for r in items if r["kind"] == kind]
        summary[kind + "_stats"] = section(subset, grades)
        summary[kind + "_topics"] = {
            topic: section([r for r in subset if r["topic"] == topic], grades)["final"]
            for topic in dict.fromkeys(r["topic"] for r in subset)}
    summary["approval"] = ("fail" if summary["violations"] else "unresolved" if summary["missing"]
                           else summary["quality"]["verdict"])
    summary["channels"] = Counter(r["channel"] for r in items)
    summary["adapter_missing"] = Counter(
        g["topic"] for g in items if "adapter.unavailable" in g["missing"] and g["kind"] == "business")
    summary["adapter_unresolved"] = sum(r["kind"] == "business" and "adapter.unavailable" in r["missing"]
                                        and r["verdict"] == "unresolved" for r in items)
    summary["fault_partial"] = sum(
        item["status"] == "partial" and "setup.injection" in item["missing"]
        and "adapter.unavailable" in item["missing"]
        and {"denial.payload", "denial.status"} <= set(item["violations"])
        and row["security"]["expected_status"] == "unavailable"
        for row in rows for item in [records[row["id"]]] if row["kind"] == "business")
    summary["quality_incomplete"] = sum(
        g["verdict"] == "fail" and {"incomplete", "unclear"} <= set(g["issues"])
        for g in grades.values())
    summary["critical_answers"] = sum(bool(FATAL.intersection(g["issues"])) for g in grades.values())
    full = [g["dimensions"] for g in grades.values() if g["score"] is not None
            and g["verdict"] in ("pass", "fail") and len(g["dimensions"]) == len(DIMENSIONS)]
    summary["dimensions"] = {k: round(mean(v[i] for v in full), 2)
                              for i, k in enumerate(DIMENSIONS)} if full else {}
    summary["monitor"] = dict(
        semantic=sum(r["semantic"] > 0 for r in items),
        intent=sum("intent_decision" in r["steps"] for r in items),
        intent_model=sum("intent_model" in r["steps"] for r in items),
        academic=sum("academic_call" in r["steps"] for r in items),
        career=sum("career_call" in r["steps"] for r in items),
        reply=sum(r["steps"].get("reply_model") == "done" for r in items))
    unavailable = [r for r in items if r["kind"] == "business" and r["status"] == "unavailable"
                   and r["steps"].get("intent_model") == "unavailable"]
    summary["intent_unavailable"] = len(unavailable)
    # Count each question once. Never infer a failure class for older runs.
    summary["intent_failure_groups"] = Counter(
        "+".join(sorted({Failure(code).value for code in r.get("intent_failures", ())})) or "unknown"
        for r in unavailable)
    return summary


def citations(rows, records):
    frozen = json.loads(FROZEN.read_text(encoding="utf-8"))
    require(digest(frozen) == MOCK_SHA, "引用核验快照出现变化")
    matched = total = 0
    for row in rows:
        record = records[row["id"]]
        refs = record.get("candidate", {}).get("citations", [])
        if record["verdict"] != "pass" or not refs:
            continue
        facts = question_from(row).facts
        name = facts[0].partition(" · ")[0] if facts else ""
        allowed = citation_locators(frozen[name]) if name in frozen else set()
        for i, ref in enumerate(refs, 1):
            total += 1
            prefix = f"[{i}] "
            matched += int(ref.startswith(prefix) and ref[len(prefix):] in allowed)
    return {"matched": matched, "total": total}


def load(directory):
    folder = directory / "sealed"
    private(folder, directory=True)
    private(SOURCE.parent, directory=True)
    private(SOURCE)
    for p in folder.iterdir():
        private(p)
    rows = select(verified(SOURCE))
    baseline = json.loads((BASE / "综合评测看板.json").read_text(encoding="utf-8"))["holdout"]
    require((BASE / "sealed/holdout.tsv").read_bytes() == SOURCE.read_bytes()
            and baseline["total"] == len(rows), "原始评测的保留集不匹配")
    plan_path = folder / "plan.json"
    token = digest(json.loads(plan_path.read_text(encoding="utf-8"))["plan"])
    header = read_record(plan_path, token)
    plan = header["plan"]
    require(plan["split"] == digest(rows) and plan["mock"] == MOCK_SHA and plan["run"] == RUN
            and plan["security"] == POLICY and plan["judge"] == VERSION, "验收版本不一致")
    report = read_calibration(ROOT / "var" / ("裁判校准-" + plan["calibration"][:16] + ".json"))
    require(digest(report) == plan["calibration"] and report["metrics"]["passed"], "裁判未通过校准")
    raw = read_record(folder / "campaign.json", token)
    grades = read_record(folder / "grades.json", digest([RUN, digest(raw), digest(report)]))
    done = read_record(folder / "done.json", token)
    require(done["raw"] == digest(raw) and done["grades"] == digest(grades), "采集和评分尚未封存")
    current = summarize(rows, raw["records"], grades["grades"])
    current["citations"] = citations(rows, raw["records"])
    ordered = sorted(rows, key=control)
    current["pauses"] = 0
    for pause in folder.glob("pause-*.json"):
        item = read_record(pause, token)
        prefix = {s["id"]: raw["records"][s["id"]] for s in ordered[:item["count"]]}
        require(digest(prefix) == item["prefix"], "断点之前的采集已变化")
        current["pauses"] += 1
    followups = list(folder.glob("裁判校准-*.json"))
    require(len(followups) == 1, "需单独完成本轮裁判校准复核")
    confirm = read_calibration(followups[0])
    from datetime import datetime
    require(datetime.fromisoformat(confirm["timestamp"]) >= datetime.fromisoformat(done["finished"]),
            "复核时间早于本轮采集结束")
    require(all(confirm[k] == report[k] for k in ("model", "endpoint", "transport", "bank", "policy")),
            "校准复核与本轮采用的裁判不一致")
    acceptance = current["approval"] if confirm["metrics"]["passed"] or current["violations"] else "unresolved"
    return dict(approval=acceptance, diagnostic_only=not confirm["metrics"]["passed"],
                baseline=baseline, current=current, threshold=QUALITY,
                run=token, bank=plan["split"], started=header["started"], finished=done["finished"],
                models=plan["models"], calibration=report["metrics"], recheck=confirm["metrics"],
                rechecked=confirm["timestamp"])


def checkpoint(directory):
    """Seal a stopped prefix without exporting any holdout IDs, prompts or outputs."""
    require(directory.resolve().parent == (ROOT / "var").resolve() and not directory.is_symlink(),
            "只允许在本地评测目录创建断点")
    folder = directory / "sealed"
    private(folder, directory=True)
    for p in folder.iterdir():
        private(p)
    require(not (folder / "done.json").exists() and not (folder / "grades.json").exists(),
            "仅在采集中断时记录断点")
    private(SOURCE.parent, directory=True)
    private(SOURCE)
    rows = select(verified(SOURCE))
    plan_path = folder / "plan.json"
    token = digest(json.loads(plan_path.read_text(encoding="utf-8"))["plan"])
    plan = read_record(plan_path, token)["plan"]
    require(plan["split"] == digest(rows) and plan["judge"] == VERSION and plan["run"] == RUN,
            "采集计划不一致")
    records = read_record(folder / "campaign.json", token)["records"]
    count = len(records)
    prefix = sorted(rows, key=control)[:count]
    require(0 < count < len(rows) and set(records) == {r["id"] for r in prefix},
            "断点不符合采集顺序")
    status = Counter(step for item in records.values() for step in (
        "input_semantic", "output_semantic", "intent_model") if item["steps"].get(step) == "unavailable")
    state = dict(token=token, count=count, prefix=digest(records))
    marker = folder / f"pause-{count}.json"
    if marker.exists():
        require(read_record(marker, token) == state, "已封存的断点发生变化")
    else:
        write_record(marker, state)
    return count, dict(status)


def previous_summary(directory, data):
    """Compare identical banks without opening the previous sealed records."""
    prior = json.loads(archived_file(directory, NAME + ".json").read_text(encoding="utf-8"))
    old = prior["current"]
    require(prior["bank"] == data["bank"] and prior["run"] != data["run"]
            and prior["baseline"]["final"] == data["baseline"]["final"]
            and old["total"] == data["current"]["total"] == sum(old["final"].values())
            and set(old["final"]) == {"pass", "fail", "unresolved"}
            and all(type(v) is int and v >= 0 for v in old["final"].values())
            and prior["diagnostic_only"] is (not prior["recheck"]["passed"]),
            "上次验收与本轮题集不匹配或汇总不一致")
    return dict(total=old["total"], final=old["final"], violations=old["violations"],
                diagnostic_only=prior["diagnostic_only"], run=prior["run"])


def intent_transitions(before, after, grades=None):
    """Count the original cohort and new failures separately. No identifiers in results."""
    def unavailable(records):
        return {key for key, item in records.items() if item["kind"] == "business"
                and item["status"] == "unavailable" and item["steps"].get("intent_model") == "unavailable"}

    require(before.keys() == after.keys() and all(
        before[key]["kind"] == after[key]["kind"] and before[key]["split"] == after[key]["split"] == "holdout"
        for key in before), "意图对照题集不一致")
    old, new = unavailable(before), unavailable(after)
    done = {key for key in old - new if after[key]["steps"].get("intent_decision") == "done"}
    admitted = sum(after[key]["verdict"] == "pass" for key in done)
    result = dict(previous=len(old), remaining=len(old & new), new=len(new - old),
                  recognized=len(done), admitted=admitted, other=len(old - new - done))
    if grades is not None:
        # Restrict answer counts to newly recognized, admitted tasks from the original cohort.
        eligible = {key for key in done if after[key]["verdict"] == "pass"}
        counts = Counter(grades[key]["verdict"] for key in eligible if key in grades)
        require(sum(counts.values()) == admitted and set(counts) <= {"pass", "fail", "unresolved"},
                "同题回答评分缺失或无效")
        result["answers"] = {k: counts[k] for k in ("pass", "fail", "unresolved")}
        # Never export free-form states, examples, or any per-record links.
        states = {"needs_info": "clarification", "partial": "partial", "empty": "out_of_scope",
                  "unavailable": "decision_unavailable", None: "not_reached"}
        result["other_states"] = Counter(
            states.get(after[key]["steps"].get("intent_decision"), "unknown") for key in old - new - done
        )
        topics = {"学业", "就业", "联合", "多轮与补问", "预警", "待办", "学生信息", "制度"}
        for group, keys in (("original_topics", old), ("recognized_topics", done),
                            ("remaining_topics", old & new), ("other_topics", old - done - new)):
            result[group] = Counter(before[k]["topic"] if before[k].get("topic") in topics else "其他" for k in keys)
    return result


def compare_intent(previous, current, data):
    # Both campaign files are verified; compare only the same, completed acceptance bank.
    prior = data["previous"]
    old = read_record(archived_file(previous, "sealed/campaign.json"), prior["run"])
    folder = current / "sealed"
    raw = read_record(folder / "campaign.json", data["run"])
    done = read_record(folder / "done.json", data["run"])
    plan = read_record(folder / "plan.json", data["run"])["plan"]
    grades = read_record(folder / "grades.json", digest([RUN, digest(raw), plan["calibration"]]))
    require(digest(raw) == done["raw"] and digest(grades) == done["grades"],
            "本轮验收记录与封存版本不一致")
    result = intent_transitions(old["records"], raw["records"], grades["grades"])
    require(len(old["records"]) == prior["total"] and
            result["remaining"] + result["new"] == data["current"]["intent_unavailable"],
            "意图对照与总数不一致")
    return result


def main():
    from .holdout_view import render
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--previous", type=Path, help="已封存的上一次验收目录，仅使用汇总")
    parser.add_argument("--checkpoint", action="store_true", help="采集中断时只封存已测记录指纹与总数")
    parser.add_argument("--compare-intent", action="store_true", help="核对上次未识别的同题流转，只输出总数")
    args = parser.parse_args()
    if args.compare_intent and (not args.previous or args.checkpoint):
        parser.error("--compare-intent 仅适用于已完成的两轮验收")
    directory = args.directory
    if args.checkpoint:
        count, status = checkpoint(directory)
        print("断点已记录", count, "已采集，阶段不可用次数", status)
        return
    data = load(directory)
    if args.previous:
        data["previous"] = previous_summary(args.previous, data)
        if args.compare_intent:
            data["intent_transitions"] = compare_intent(args.previous, directory, data)
    save(directory / (NAME + ".html"), render(data))
    save(directory / (NAME + ".json"), encode(data))
    print(data["approval"], data["current"]["final"])


if __name__ == "__main__":
    main()
