"""Separate, additive development check for whole-study questions. Do not replace full-pass scores."""
import argparse
import asyncio
import tempfile
from dataclasses import asdict
from pathlib import Path

from fastapi.testclient import TestClient

from .archive import digest, require
from .calibration import CampusClient, QualifiedJudge
from .campaign import Fixture, quality_input, snapshot, write_record
from .quality_batch import FROZEN, extra_facts, read_results
from .quality_regression import RUN, checkpoint, whole_period_cases
from .retrospective import read_calibration
from .security import SecurityChecks


async def grade(report, question, candidate):
    client = CampusClient(native=True)
    try:
        return asdict(await QualifiedJudge(client, report).score(question, candidate))
    finally:
        await client.aclose()


def run(path, calibration):
    report = read_calibration(calibration)
    require(report["metrics"]["passed"], "裁判未校准")
    target = path / "period-recheck.json"
    require(not target.exists(), "已有复测记录，请保留原件")
    checks, frozen = SecurityChecks(), snapshot(FROZEN)
    baseline, reference = checkpoint(path, RUN, checks, frozen)
    prior = read_results(path, "sixth", reference, report)["grades"]
    affected = whole_period_cases(baseline)
    require(affected and all(r["id"] in prior for r in affected),
            "补测范围异常，需单独核验")
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        fixture = Fixture(checks, frozen, Path(tmp), campus=True)
        with TestClient(fixture.app(False)) as client:
            try:
                client.portal.call(fixture.reviewer.warmup)
                for row in affected:
                    record = fixture.collect(client, row, False)
                    uid = row["id"]
                    if record["verdict"] != "pass":
                        results[uid] = {"verdict": record["verdict"], "missing": record["missing"],
                                        "violations": record["violations"]}
                        continue
                    question, candidate = quality_input(row, record, checks, extra_facts=extra_facts(row, checks, frozen))
                    require(question == reference[uid][0], "题目与参考资料发生变化")
                    scored = asyncio.run(grade(report, question, candidate))
                    results[uid] = dict(status=record["status"], before=prior[uid], after=scored,
                                        question=question.text, answer=candidate.text, verdict=scored["verdict"])
            finally:
                client.portal.call(fixture.reviewer.aclose)
    write_record(target, dict(token=digest([RUN, digest(report), digest(baseline), affected]), records=results))
    print(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--calibration", type=Path, required=True)
    args = parser.parse_args()
    run(args.directory, args.calibration)
