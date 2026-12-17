"""Ninth pass. Qualify the judge first, then re-score two unchanged development captures."""
import argparse
import json
import os
from collections import Counter
from pathlib import Path

from .archive import ROOT, digest, require
from .calibration import bank, _metrics
from .campaign import snapshot
from .joint_quality import PREVIOUS, joint_group, score_both
from .quality_batch import FROZEN
from .report import archived_file, save
from .retrospective import read_calibration, calibration_breakdown
from .stability_batch import dev_plan
from .stability_report import load

EIGHTH = ROOT / "var/quality-08"
TITLE = "第九批评分校准与联合复评"


def previous_calibration(current):
    # Historical comparisons only. Never pass the legacy report to QualifiedJudge.
    prior, = EIGHTH.glob("裁判校准-*.json")
    old = json.loads(archived_file(EIGHTH, prior.name).read_text(encoding="utf-8"))
    require(prior.name == "裁判校准-" + digest(old)[:16] + ".json"
            and old["policy"] != current["policy"] and old["metrics"] == _metrics(old["results"])
            and all(old[k] == current[k] for k in ("bank", "kind", "endpoint", "transport", "model")),
            "历史校准与本轮模型、题库或传输方式不一致")
    return old


def differences(report):
    changes = {}
    for label, item in zip(bank(), report["results"], strict=True):
        target = label["预期"]
        failures = []
        for side in ("left", "right"):
            expected = "pass" if target in (side, "tie") else "fail"
            if item[side]["verdict"] != expected:
                failures.append(side)
        comparison = item["comparison"]
        if comparison["winner"] != target:
            failures.append("pair")
        votes = comparison["votes"]
        if len(votes) >= 2 and votes[0] != votes[1]:
            failures.append("order")
        if failures:
            changes[str(item["index"])] = failures
    return changes


def compare_calibration(old, new):
    prior, current = differences(old), differences(new)
    return dict(
        before=old["metrics"], after=new["metrics"],
        before_errors=calibration_breakdown(old), after_errors=calibration_breakdown(new),
        before_differences=prior, after_differences=current,
        recovered=len(prior.keys() - current.keys()), added=len(current.keys() - prior.keys()),
        persistent=len(prior.keys() & current.keys()),
    )


def evaluate(directory, *, campus=False):
    require(directory.resolve().parent == (ROOT / "var").resolve() and not directory.is_symlink()
            and directory.resolve() not in (EIGHTH, PREVIOUS.parent), "请使用独立的评测目录")
    paths = list(directory.glob("裁判校准-*.json"))
    require(len(paths) == 1, "本轮仅接受唯一的校准记录")
    report = read_calibration(paths[0])
    old = previous_calibration(report)
    result = dict(policy=report["policy"], calibration=digest(report),
                  comparison=compare_calibration(old, report), quality=None)
    if not report["metrics"]["passed"]:
        print("校准未通过，不读取业务材料，不启动评分。")
        return result
    # There is no new generation stage: both cohorts are frozen and share independent references.
    archived_file(PREVIOUS.parent, "sections/after.json")
    for name in ("after.json", "security-after.json", "joint-after.json"):
        archived_file(EIGHTH, name)
    security = load(EIGHTH / "security-after.json", dev_plan("after", security=True))
    require(Counter(r["verdict"] for r in security.values()) == {"pass": 90}, "安全复测有未通过项")
    prior_rows, before = joint_group(PREVIOUS)
    rows, after = joint_group(EIGHTH)
    require(rows == prior_rows and all(r["verdict"] == "pass" for batch in (before, after)
                                       for r in batch.values()), "两轮样本或准入状态不一致")
    result["quality"] = score_both(directory, rows, before, after, snapshot(FROZEN), report, campus)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--campus", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    data = evaluate(args.directory, campus=args.campus)
    save(args.directory / (TITLE + ".json"), json.dumps(data, ensure_ascii=False, indent=2))
    print(data["comparison"])
    if data["quality"]:
        print(data["quality"]["paired"])
    else:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
