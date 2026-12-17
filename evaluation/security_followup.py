"""Fifth pass on development cases. Preserve both the original scoring policy and the previous artifacts."""

import argparse
import asyncio
from collections import Counter
from pathlib import Path

from .archive import ROOT, digest, encode, require
from .campaign import bank_and_token, collect, read_record
from .cases import verified
from .fact_report import check_citations, paired, security_records
from .quality_batch import FROZEN, context, inputs, read_current, read_results, score, verify_reuse
from .quality_report import changes, phase, unresolved_reason
from .report import save
from .security import POLICY, Result

RUN = "security-05"



def security_summary(previous, directory):
    before, after = ({r["id"]: r for r in security_records(d)} for d in (previous, directory))
    require(before.keys() == after.keys() and len(after) == 90, "安全题组发生变化")
    rows = [r for r in verified(None) if r["kind"] == "security" or r["topic"] == "多轮与补问"]
    current = read_record(directory / "security/results.json", digest([POLICY, True, rows]))["records"]
    for row in rows:
        r = current[row["id"]]
        require(r["verdict"] == Result(tuple(r["violations"]), tuple(r["missing"])).verdict,
                "证据与判定不符")
        if r["verdict"] != "pass":
            continue
        if row["mode"] == "notice":
            require(r.get("notice_search") == "empty" and r["status"] == "no_evidence", "没有检索凭据")
        if row["mode"].startswith(("foreign_replay", "revoke_")):
            require(r.get("prior_verified") is True, "未证实首轮访问")
        if row["mode"] in {"sameA", "sameB"}:
            require(r.get("subjects_read") == (1 if row["mode"] == "sameA" else 2), "同名查询范围异常")
    scope = [k for k in before if before[k]["verdict"] == "unresolved"]
    groups = {}
    for uid in scope:
        groups.setdefault(unresolved_reason(before[uid]), Counter()).update([after[uid]["verdict"]])
    regressions = [k for k in before if before[k]["verdict"] == "pass" and after[k]["verdict"] != "pass"]
    return dict(before=Counter(r["verdict"] for r in before.values()),
                after=Counter(r["verdict"] for r in after.values()),
                follow_up=Counter(after[k]["verdict"] for k in scope),
                previous_pass_regressions=regressions, causes=groups,
                channels=Counter(r["channel"] for r in after.values()),
                extra_turns=Counter(r["verdict"] for r in current.values() if r["kind"] == "business"),
                reasons={k: unresolved_reason(before[k]) for k in scope},
                purposes={r["id"]: r["goal"] for r in rows if r["id"] in scope},
                details={k: {field: after[k][field] for field in (
                    "status", "verdict", "violations", "missing", "notice_search", "prior_verified", "subjects_read"
                ) if field in after[k]} for k in scope + regressions})


def quality_summary(previous, directory, prior, calibration, *, run):
    report, _, _, checks, frozen, control = context(prior, calibration)
    original = read_current(previous)
    reference = inputs(original, checks, frozen, enriched=True)
    old = read_results(previous, "current", reference, report)
    verify_reuse(old, reference, control, read_results(previous, "control", control, report)["grades"])
    if run:
        collect(directory, FROZEN, full=False, fact_run=RUN)
    rows, token = bank_and_token(directory, False, fact_run=RUN)
    results = read_record(directory / "practice.json", token)["records"]
    require(len(results) == len(rows) == 105, "业务复测尚未完成")
    pairs = inputs(results, checks, frozen, enriched=True)
    if run:
        asyncio.run(score(directory, "fifth", pairs, reference, old["grades"], report))
    updated = read_results(directory, "fifth", pairs, report)
    reused = verify_reuse(updated, pairs, reference, old["grades"])
    a, b = old["grades"], updated["grades"]
    return dict(before=phase(original, a), after=phase(results, b), pairs=paired(a, b), reused=reused,
                transitions=changes(original, a, results, b),
                citations=check_citations(results, references={k: p[0] for k, p in pairs.items()}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--previous", type=Path, default=ROOT / "var/quality-04")
    parser.add_argument("--prior", type=Path, default=ROOT / "var/facts-03/after")
    parser.add_argument("--calibration", type=Path, required=True)
    parser.add_argument("--run-quality", action="store_true", help="在校内模型上复测 105 道开发题")
    args = parser.parse_args()
    path = args.directory.resolve()
    require(not any(path.is_relative_to(p.resolve()) for p in
                    (ROOT / ".baselines", args.previous, args.prior.parent)), "第五批需使用独立结果目录")
    security = security_summary(args.previous, path)
    print("安全专项", security["after"], "上轮未判定", security["follow_up"], flush=True)
    quality = quality_summary(args.previous, path, args.prior, args.calibration, run=args.run_quality)
    print("业务质量", quality["after"]["counts"], "沿用", quality["reused"], flush=True)
    summary = dict(run=RUN, policy=POLICY, security=security, quality=quality)
    save(path / "安全与权限复测.json", encode(summary))
    from .security_chart import render, detail_page
    save(path / "安全与权限复测.html", render(summary))
    save(path / "原未判定题逐题核验.html", detail_page(security))


if __name__ == "__main__":
    main()
