"""Run only the frozen 75-case split. No practice checkpoints, tuning or previous grades."""
import argparse
import asyncio
import hashlib
import json
import os
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import httpx
from Backend.changfeng.main import Settings
from Backend.text_model import TextModelSettings

from .archive import MOCK_SHA, ROOT, digest, require
from .calibration import CampusClient, QualifiedJudge
from .campaign import _collect_rows, control, quality_input, read_record, snapshot, write_record
from .cases import PLAN, verified
from .judge import Grade, MODEL, VERSION
from .quality_batch import FROZEN, extra_facts
from .retrospective import BASE_MODEL, read_calibration
from .security import MOCK, POLICY, Result, SecurityChecks

SOURCE = ROOT / "var/sealed/holdout.tsv"
RUN = "independent-75-v1"


def private(path, *, directory=False):
    require(not path.is_symlink() and (path.is_dir() if directory else path.is_file())
            and not path.stat().st_mode & 0o077, "缺少封存文件或权限过宽")


def select(rows):
    selected = [r for r in rows if r["split"] == "holdout"]
    require(len({r["id"] for r in rows}) == len(rows)
            and Counter(r["kind"] for r in selected) == PLAN["holdout"], "保留题存在交叉、重复或缺失")
    return selected


def source_hash():
    # Include local uncommitted runtime files, without copying any environment files.
    paths = [p for root in (ROOT.parent / "Backend", MOCK) for p in root.rglob("*")
             if p.is_file() and p.suffix in (".py", ".json", ".toml", ".yaml", ".txt", ".md")
             and not any(part.startswith(".") for part in p.relative_to(root).parts)]
    paths += [ROOT / (key + ".py") for key in (
        "archive", "calibration", "campaign", "case_evidence", "cases", "holdout", "judge",
        "quality_batch", "retrospective", "security", "dashboard")]
    paths += [ROOT / "protocol.json", ROOT / "bank/manifest.json"]
    return digest({str(p.relative_to(ROOT.parent)): hashlib.sha256(p.read_bytes()).hexdigest()
                   for p in paths})


def model_versions():
    guard = Settings(_env_file=None).review_ollama_model
    url = str(TextModelSettings().base_url).rstrip("/").removesuffix("/v1")
    with httpx.Client(timeout=10, trust_env=False) as session:
        raw = session.get(url + "/api/tags").raise_for_status().json()
    versions = {v["name"]: v["digest"] for v in raw["models"] if v["name"] in {MODEL, BASE_MODEL, guard}}
    require(len(versions) == 3, "校内模型不齐全")
    return versions


def validate(rows, records, grades=None):
    require({r["id"] for r in rows} == set(records), "保留题采集记录不完整")
    for row in rows:
        item = records[row["id"]]
        require(all(item[k] == row[k] for k in ("id", "split", "kind", "topic"))
                and item["channel"] == ("fixture" if control(row) else "chat")
                and item["verdict"] == Result(tuple(item["violations"]), tuple(item["missing"])).verdict,
                "保留题记录与采集计划不一致")
    eligible = {uid for uid, item in records.items()
                if item["kind"] == "business" and item["verdict"] == "pass"}
    if grades is not None:
        require(set(grades) == eligible, "裁判记录与通过准入的业务题不一致")
    return eligible


async def assess(rows, raw, report, folder, frozen):
    records = raw["records"]
    eligible = validate(rows, records)
    token = digest([RUN, digest(raw), digest(report)])
    path = folder / "grades.json"
    state = read_record(path, token) if path.exists() else dict(token=token, grades={})
    grades = state["grades"]
    require(set(grades) <= eligible, "出现计划外评分")
    checks = SecurityChecks()
    client = CampusClient(native=True)
    print("完成采集", len(records), "业务准入", len(eligible), flush=True)
    try:
        judge = QualifiedJudge(client, report)
        errors = 0
        for row in rows:
            uid = row["id"]
            if uid not in eligible or uid in grades:
                continue
            try:
                facts = extra_facts(row, checks, frozen)
                pair = quality_input(row, records[uid], checks, extra_facts=facts)
            except ValueError:
                grade = Grade("unresolved", issues=("export_check",))
            else:
                grade = await judge.score(*pair)
            grades[uid] = asdict(grade)
            write_record(path, state)
            errors = errors + 1 if "invalid_result" in grade.issues else 0
            require(errors < 3, "裁判连续三次返回无效结果，已保存进度")
            print("已评", len(grades), "/", len(eligible), flush=True)
    finally:
        await client.aclose()
    validate(rows, records, grades)
    write_record(path, state)


def run(directory, calibration, resume=False):
    os.umask(0o077)
    require(directory.resolve().parent == (ROOT / "var").resolve() and not directory.is_symlink(),
            "请在 var 中使用独立目录")
    folder = directory / "sealed"
    private(SOURCE.parent, directory=True)
    private(SOURCE)
    rows = select(verified(SOURCE))
    report = read_calibration(calibration)
    client = CampusClient(native=True)
    try:
        QualifiedJudge(client, report)
    finally:
        asyncio.run(client.aclose())
    frozen = snapshot(FROZEN)
    plan = dict(run=RUN, split=digest(rows), source=source_hash(), mock=MOCK_SHA,
                security=POLICY, judge=VERSION, calibration=digest(report), models=model_versions())
    token = digest(plan)
    if not resume:
        directory.mkdir(mode=0o700)
        folder.mkdir(mode=0o700)
        write_record(folder / "plan.json", dict(token=token, plan=plan, started=now()))
    private(directory, directory=True)
    private(folder, directory=True)
    for p in folder.iterdir():
        private(p)
    require(read_record(folder / "plan.json", token)["plan"] == plan and not (folder / "done.json").exists(),
            "计划已改变或已经完成")
    print("计划已验证", len(rows), "题，采集指纹", token[:12], flush=True)
    path = folder / "campaign.json"
    _collect_rows(rows, token, FROZEN, path)
    require(plan["source"] == source_hash(), "采集期间实现版本发生变化")
    raw = read_record(path, token)
    asyncio.run(assess(rows, raw, report, folder, frozen))
    grades = read_record(folder / "grades.json", digest([RUN, digest(raw), digest(report)]))
    require(plan["source"] == source_hash() and plan["models"] == model_versions(),
            "验收期间实现或模型版本发生变化")
    write_record(folder / "done.json", dict(token=token, finished=now(), raw=digest(raw), grades=digest(grades)))
    print("独立验收记录已封存", flush=True)


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--calibration", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    run(args.directory, args.calibration, args.resume)
