"""Collect and grade only the authorized, frozen development cohort in an isolated directory."""
import argparse
import asyncio
from collections import Counter
from pathlib import Path

from .archive import ROOT, require
from .campaign import assess, collect, read_calibration
from .security import POLICY


def run(directory, calibration, phase):
    require(not directory.resolve().is_relative_to((ROOT / ".baselines").resolve()), "禁止写入基线")
    require(read_calibration(calibration)["metrics"]["passed"], "裁判校准未通过")
    snapshot = ROOT / ".baselines/V1/var/frozen-mock.json"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    records = collect(directory, snapshot, full=False, fact_run=phase)
    print(phase, POLICY, "准入", Counter(r["verdict"] for r in records.values()), flush=True)
    grades = asyncio.run(assess(directory, calibration, full=False, fact_run=phase))
    print(phase, "评分", Counter(r["verdict"] for r in grades.values()), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--phase", required=True, choices=["before", "after"])
    parser.add_argument("--calibration", required=True, type=Path)
    args = parser.parse_args()
    run(args.directory, args.calibration, args.phase)
