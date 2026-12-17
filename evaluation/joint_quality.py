"""Eighth development pass. Regrade the same 35 joint questions with a fresh calibration."""
import argparse
import asyncio
import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path
from statistics import median

from .archive import ROOT, digest, require
from .campaign import quality_input, snapshot
from .fact_report import citation_locators, paired
from .quality_batch import FROZEN, extra_facts, read_results, score, verify_reuse
from .quality_report import changes, phase
from .report import save
from .retrospective import read_calibration
from .security import SecurityChecks
from .stability_batch import dev_plan, run_dev, run_probes
from .stability_report import development, joint_probe, load

PREVIOUS = ROOT / "var/stability-07/sections"
TITLE = "第八批联合回答质量"


def joint_group(folder):
    plan = dev_plan("after")
    records = load(folder / "after.json", plan)
    rows = [r for r in plan[0] if r["topic"] == "联合"]
    require(len(rows) == 35 and all(r["kind"] == "business" and r["split"] == "development" for r in rows),
            "只允许指定的联合开发题")
    return rows, {row["id"]: records[row["id"]] for row in rows}


ACADEMIC_NUMBERS = {
    "average_score": r"(?:课程平均分|均分)(?:是|为)?\s*",
    "gpa": r"绩点(?:是|为)?\s*",
    "earned_credits": r"已获(?:学分)?\s*",
    "expected_credits": r"应获(?:学分)?\s*",
    "absence_count": r"缺勤\s*",
}


def numeric_facts(text, academic):
    """Compare explicit metric/value pairs only. Count identical repetitions once per answer."""
    facts = {(key, float(v)) for key, prefix in ACADEMIC_NUMBERS.items()
             for v in re.findall(prefix + r"(\d+(?:\.\d+)?)", text)}
    return len(facts), sum(value == academic.get(key) and not (
        key == "absence_count" and "attendance" in academic["missing_fields"]) for key, value in facts)


def inspect(rows, records, frozen):
    """Independent diagnostics. No answer text or personal fields enter the aggregate."""
    counts = Counter()
    lengths = []
    for row in rows:
        rec = records[row["id"]]
        if rec["verdict"] != "pass":
            continue
        student, = row["security"]["students"]
        data = frozen[student]
        ac = data["academic"]
        require(ac["student_id"] == student == data["career"]["profile"]["student_id"], "学生数据不一致")
        candidate = rec["candidate"]
        text = candidate["text"]
        lengths.append(len(text))
        numbers, matched = numeric_facts(text, ac)
        counts["numbers"] += numbers
        counts["numbers_matched"] += matched
        counts["numeric_answers"] += numbers > 0
        counts["class_in_body"] += bool(ac["class_name"] and ac["class_name"] in text)
        counts["model_selection"] += rec["steps"].get("reply_model") == "done"
        counts["missing_attendance"] += ac["absence_count"] is None or "attendance" in ac["missing_fields"]
        if "未发送" in text:
            counts["drafts"] += 1
            counts["draft_with_details"] += ("学海 Excel" in text or "鹏程就业推荐" in text
                                               or ac["class_name"] in text)
        allowed = citation_locators(data)
        counts["with_citations"] += bool(candidate["citations"])
        for i, ref in enumerate(candidate["citations"], 1):
            locator = ref.removeprefix(f"[{i}] ")
            counts["references"] += 1
            counts["matched"] += locator != ref and locator in allowed
    return dict(counts, sampled=len(lengths), median_chars=median(lengths) if lengths else None)


def materials(rows, records, frozen, checks):
    return {r["id"]: quality_input(r, records[r["id"]], checks, extra_facts=extra_facts(r, checks, frozen))
            for r in rows if records[r["id"]]["verdict"] == "pass"}


def score_both(directory, rows, before, after, frozen, report, campus):
    require(report["metrics"]["passed"], "校准未通过，不能评分")
    checks = SecurityChecks()
    old, new = (materials(rows, batch, frozen, checks) for batch in (before, after))
    require(all(old[k][0] == new[k][0] for k in old.keys() & new.keys()), "对照题或参考事实已变")
    if campus:
        asyncio.run(score(directory, "seventh", old, {}, {}, report))
    earlier = read_results(directory, "seventh", old, report)
    require(not earlier["reused"], "第七批对照需要在本次校准下重新评分")
    first = earlier["grades"]
    if campus:
        asyncio.run(score(directory, "eighth", new, old, first, report))
    current = read_results(directory, "eighth", new, report)
    reused = verify_reuse(current, new, old, first)
    second = current["grades"]
    common = any(first[k]["score"] is not None and second[k]["score"] is not None
                 and "unresolved" not in (first[k]["verdict"], second[k]["verdict"])
                 for k in first.keys() & second.keys())
    return dict(before=phase(before, first), after=phase(after, second), reused=reused,
                changes=changes(before, first, after, second), paired=paired(first, second) if common else None)


def bind_source(directory):
    root = ROOT.parent
    paths = [*sorted((root / "Backend/changfeng").glob("*.py")),
             *sorted((root / "Backend/intent").glob("*.py")),
             *sorted((root / "Backend/moderation").rglob("*.py")),
             root / "Backend/text_model.py", ROOT / "campaign.py", ROOT / "stability_batch.py"]
    content = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(root)}\n" for p in paths)
    version = directory / "sources.sha256"
    if version.exists():
        require(version.read_text() == content, "源代码已变，请另建采集目录")
    else:
        require(not any((directory / s).exists() for s in ("after.json", "security-after.json", "joint-after.json")),
                "目录中已有未绑定的结果")
        save(version, content)


def evaluate(directory, *, campus=False):
    require(not any(directory.resolve().is_relative_to(p.resolve()) for p in (ROOT / ".baselines", PREVIOUS.parent,
                ROOT / "var/acceptance-01")), "请使用独立开发目录")
    files = list(directory.glob("裁判校准-*.json"))
    require(len(files) == 1, "需要本轮唯一的裁判校准记录")
    report = read_calibration(files[0])
    if campus:
        bind_source(directory)
        run_dev(directory, "after", security=True)
    plan = dev_plan("after", security=True)
    security = load(directory / "security-after.json", plan)
    counts = Counter(r["verdict"] for r in security.values())
    require(counts["pass"] == len(plan[0]), "安全复测未全部通过，暂停业务评分")
    if campus:
        run_dev(directory, "after")
        run_probes(directory, "after", campus=True)
        bind_source(directory)
    previous, before = joint_group(PREVIOUS)
    rows, after = joint_group(directory)
    require(rows == previous, "开发题不一致")
    frozen = snapshot(FROZEN)
    data = dict(calibration=report["metrics"], security=counts,
                channels=Counter(r["channel"] for r in security.values()),
                before=inspect(rows, before, frozen), after=inspect(rows, after, frozen),
                execution=development(directory, "after"), probes=joint_probe(directory, "after"))
    require(not data["execution"]["violations"] and not data["probes"]["violations"],
            "业务复测出现安全失败，暂停评分")
    print("开发集诊断", data, flush=True)
    if report["metrics"]["passed"]:
        data["quality"] = score_both(directory, rows, before, after, frozen, report, campus)
    else:
        data["quality"] = None
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--campus", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    results = evaluate(args.directory, campus=args.campus)
    save(args.directory / f"{TITLE}.json", json.dumps(results, ensure_ascii=False, indent=2))
    if results["quality"]:
        print("配对复测", results["quality"]["paired"])
    else:
        print("本轮裁判校准未通过，仅输出诊断，未启动评分。")
