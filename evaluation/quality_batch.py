"""Fourth development pass. Compare evidence changes on the same archived answers first."""
import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from .archive import ROOT, digest, require
from .calibration import CampusClient, QualifiedJudge
from .campaign import (bank_and_token, collect, quality_input, read_record, snapshot, write_record)
from .cases import case_from, question_from
from .fact_report import load_phase
from .intent_batch import cohort
from .retrospective import read_calibration
from .security import SecurityChecks

FROZEN = ROOT / ".baselines/V1/var/frozen-mock.json"
PHASE = "quality-04"


def extra_facts(row, checks, frozen):
    """Independent of the answer. Only project public reference fields for this authorized subject."""
    if question_from(row).category not in ("就业", "联合"):
        return ()
    case = case_from(row)
    ids = case.students
    allowed, _ = checks.scope(case)
    require(len(ids) == 1 and ids[0] in allowed, "缺少本题的就业资料查询权限")
    data = frozen[ids[0]]["career"]
    profile = data["profile"]
    require(profile["student_id"] == ids[0] and profile["name"] == checks.students[ids[0]]["name"],
            "就业快照的学生关联错误")
    prefs = profile.get("preferences") or {}
    missing = [label for key, label in (("city_ids", "求职城市"), ("role_ids", "岗位方向")) if not prefs.get(key)]
    groups = [f'就业快照版本 {data["dataset_version"]}，{profile["major"]}，{profile["degree"]}，'
              f'预计 {profile["graduation_year"]} 届。' + ("意向待补充项为" + "、".join(missing) + "。" if missing else "")]
    recruitment = data["recruitment"]
    names = dict(zip(profile["skill_ids"] or [], profile["skills"], strict=True))
    jobs = [item["match"] for item in recruitment["ranked_jobs"]] + recruitment["unranked_jobs"]
    for match in jobs:
        job = match["job"]
        required = (job["requirements"] or {}).get("required_skill_ids") or []
        require(match["decision"] == "eligible" and not match["missing_fields"]
                and set(required).issubset(names), "岗位与已确认技能的证据不一致")
        skills = "、".join(names[key] for key in required)
        if skills and "skill_ids" in (match["matched_conditions"] or []):
            groups.append(f'{job["title"]}已核对的必备技能为{skills}。岗位职责包括'
                          + "、".join((job["duties"] or [])[:2]) + "。")
    for alum in data["alumni"]["cases"].values():
        destinations = "、".join(" ".join(d[k] for k in ("type", "city", "organization", "position") if d[k])
                                 for d in alum["destinations"])
        groups.append(f'匿名往届案例，{alum["graduation_year"]} 届，相似度 {alum["similarity"]}%，{destinations}。')
    return tuple(groups)


def inputs(records, checks, frozen, *, enriched):
    results = {}
    rows = cohort()
    require(set(records) == {row["id"] for row in rows}, "缺少开发题记录")
    for row in rows:
        uid = row["id"]
        require(all(row[key] == records[uid][key] for key in ("id", "split", "kind", "topic")),
                "开发题记录与题库不一致")
        if records[uid]["verdict"] != "pass":
            continue
        extra = extra_facts(row, checks, frozen) if enriched else ()
        results[uid] = quality_input(row, records[uid], checks, extra_facts=extra)
    return results


def fingerprint(pair):
    return digest([asdict(obj) for obj in pair])


def read_current(path):
    rows, token = bank_and_token(path, False, fact_run=PHASE)
    source = read_record(path / "practice.json", token)
    records = source["records"]
    require(set(records) == {r["id"] for r in rows}, "未完成采集")
    return records


def score_token(pairs, report, phase):
    return digest([PHASE, phase, digest(report), {key: fingerprint(pair) for key, pair in pairs.items()}])


def read_results(path, phase, pairs, report):
    data = read_record(path / f"{phase}.json", score_token(pairs, report, phase))
    require(set(data["grades"]) == set(pairs), "尚有待评分题目")
    return data


def verify_reuse(data, pairs, reference, previous):
    expected = {k for k in pairs.keys() & reference.keys() if fingerprint(pairs[k]) == fingerprint(reference[k])}
    require(len(data["reused"]) == len(expected) and set(data["reused"]) == expected
            and all(data["grades"][k] == previous[k] for k in expected), "沿用评分的材料或判定不一致")
    return len(expected)


async def score(path, phase, pairs, reference, previous, report):
    # Reuse only a byte-identical, previously adjudicated input, including question, facts and citations.
    token = score_token(pairs, report, phase)
    dest = path / f"{phase}.json"
    saved = read_record(dest, token) if dest.exists() else dict(token=token, grades={}, reused=[])
    grades = saved["grades"]
    client = CampusClient(native=True)
    try:
        judge = QualifiedJudge(client, report)
        errors = 0
        for uid, pair in pairs.items():
            if uid in grades:
                continue
            if uid in previous and fingerprint(pair) == fingerprint(reference[uid]):
                grades[uid] = previous[uid]
                saved["reused"].append(uid)
            else:
                grades[uid] = asdict(await judge.score(*pair))
            write_record(dest, saved)
            errors = errors + 1 if "invalid_result" in grades[uid]["issues"] else 0
            require(errors < 3, "连续三次无效评分，已保留进度")
            if len(grades) % 10 == 0:
                print(phase, "已评", len(grades), "其中完全相同", len(saved["reused"]), flush=True)
    finally:
        await client.aclose()
    print(phase, Counter(g["verdict"] for g in grades.values()), "沿用", len(saved["reused"]), flush=True)


def context(prior, calibration):
    report = read_calibration(calibration)
    require(report["metrics"]["passed"], "校准未通过")
    records, grades = load_phase(prior, "after", report)
    checks, frozen = SecurityChecks(), snapshot(FROZEN)
    control = inputs(records, checks, frozen, enriched=True)
    require(set(grades) == set(control), "原版准入评分不完整")
    return report, records, grades, checks, frozen, control


def run(directory, prior, calibration, phase):
    require(not directory.resolve().is_relative_to((ROOT / ".baselines").resolve())
            and not directory.resolve().is_relative_to(prior.resolve().parent), "请使用独立输出目录")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    report, records, grades, checks, frozen, control = context(prior, calibration)
    if phase == "control":
        raw = inputs(records, checks, frozen, enriched=False)
        asyncio.run(score(directory, phase, control, raw, grades, report))
    else:
        comparison = read_results(directory, "control", control, report)
        verify_reuse(comparison, control, inputs(records, checks, frozen, enriched=False), grades)
        updated = collect(directory, FROZEN, full=False, fact_run=PHASE)
        print("本轮准入", Counter(v["verdict"] for v in updated.values()), flush=True)
        current = inputs(updated, checks, frozen, enriched=True)
        asyncio.run(score(directory, phase, current, control, comparison["grades"], report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--prior", type=Path, required=True)
    parser.add_argument("--calibration", type=Path, required=True)
    parser.add_argument("--phase", choices=["control", "current"], required=True)
    args = parser.parse_args()
    run(args.directory, args.prior, args.calibration, args.phase)
