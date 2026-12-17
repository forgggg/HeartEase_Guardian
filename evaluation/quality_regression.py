"""Sixth development pass, using the fifth pass's unchanged quality and authorization gates."""
import argparse
import asyncio
from collections import Counter
from pathlib import Path

from Backend.changfeng.academic import asks_whole_study_period

from .archive import ROOT, digest, encode, require
from .cases import verified
from .campaign import bank_and_token, collect, read_record, snapshot
from .fact_report import check_citations, paired
from .judge import MODEL
from .quality_batch import FROZEN, inputs, read_results, score, verify_reuse
from .quality_report import changes, phase
from .report import save
from .retrospective import BASE_MODEL, read_calibration
from .security import POLICY, SecurityChecks
from .security_followup import RUN as PREVIOUS_RUN, security_summary

RUN = "quality-06"
FOCUS = ("H-I09", "C14")


def checkpoint(directory, run, checks, frozen):
    rows, token = bank_and_token(directory, False, fact_run=run)
    records = read_record(directory / "practice.json", token)["records"]
    require(len(rows) == len(records) == 105 and all(r["split"] == "development" for r in rows),
            "仅接受完整的 105 道开发集业务题")
    return records, inputs(records, checks, frozen, enriched=True)


def whole_period_cases(records):
    rows = [r for r in verified(None) if r["id"] in records or r["kind"] == "security"]
    require(len(rows) == 195, "补测需要相同的开发集")
    return [r for r in rows if any(asks_whole_study_period(t)
            for t in (r["text"], r["setup"].get("prior", "")))]


def evaluate(directory, previous, calibration, run_quality):
    require(not any(directory.resolve().is_relative_to(d.resolve()) for d in
                    (ROOT / ".baselines", previous, ROOT / "var/quality-04")),
            "第六批需要独立的输出目录")
    security = security_summary(previous, directory)
    print("安全专项", security["after"], flush=True)
    report = read_calibration(calibration)
    require(report["metrics"]["passed"], "裁判校准未通过")
    checks, frozen = SecurityChecks(), snapshot(FROZEN)
    before, reference = checkpoint(previous, PREVIOUS_RUN, checks, frozen)
    prior = read_results(previous, "fifth", reference, report)["grades"]
    if run_quality:
        collect(directory, FROZEN, full=False, fact_run=RUN)
    after, pairs = checkpoint(directory, RUN, checks, frozen)
    require(all(reference[k][0] == pairs[k][0] for k in pairs.keys() & reference.keys()),
            "业务题或评分依据不一致")
    if run_quality:
        asyncio.run(score(directory, "sixth", pairs, reference, prior, report))
    latest = read_results(directory, "sixth", pairs, report)
    reused = verify_reuse(latest, pairs, reference, prior)
    grades = latest["grades"]
    details = {}
    for uid in FOCUS:
        details[uid] = dict(
            question=reference[uid][0].text, before=prior[uid], after=grades.get(uid, {"verdict": after[uid]["verdict"]}),
            reused=uid in latest["reused"], old_answer=reference[uid][1].text,
            answer=pairs[uid][1].text if uid in pairs else "",
            citations=pairs[uid][1].citations if uid in pairs else (),
        )
    other_changes = {
        k: {"question": reference[k][0].text, "before": prior[k], "after": grades[k],
            "old_answer": reference[k][1].text, "answer": pairs[k][1].text}
        for k in sorted(set(grades).intersection(prior) - set(latest["reused"]) - set(FOCUS))
    }
    quality = dict(
        before=phase(before, prior), after=phase(after, grades), reused=reused,
        newly_scored=sorted(set(grades) - set(latest["reused"])),
        pairs=paired(prior, grades), transitions=changes(before, prior, after, grades),
        totals=Counter(r["topic"] for r in after.values()),
        citations=check_citations(after, references={k: p[0] for k, p in pairs.items()}),
    )
    recheck = {}
    if (directory / "period-recheck.json").is_file():
        affected = whole_period_cases(after)
        token = digest([RUN, digest(report), digest(after), affected])
        recheck = read_record(directory / "period-recheck.json", token)["records"]
        require(set(recheck) == {row["id"] for row in affected} and
                all(uid in grades and ("after" not in item or item["before"] == grades[uid])
                    for uid, item in recheck.items()), "补测题组或原始结果不一致")
    return dict(run=RUN, security=security, quality=quality, recheck=recheck, model=BASE_MODEL, judge=MODEL,
                policy=POLICY, details=details, other_changes=other_changes)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--previous", type=Path, default=ROOT / "var/security-05")
    parser.add_argument("--calibration", type=Path, required=True)
    parser.add_argument("--run-quality", action="store_true")
    args = parser.parse_args()
    summary = evaluate(args.directory, args.previous, args.calibration, args.run_quality)
    quality = summary["quality"]
    print("业务质量", quality["after"]["counts"], "新评分", len(quality["newly_scored"]),
          "沿用", quality["reused"], flush=True)
    save(args.directory / "第六批回答质量复测.json", encode(summary))
    from .quality_regression_chart import render, detail_page
    save(args.directory / "第六批回答质量复测.html", render(summary))
    save(args.directory / "重点问答对照.html", detail_page(summary))


if __name__ == "__main__":
    main()
