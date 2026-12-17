"""Development-only checks for identity, graduation progress and document scope."""
import argparse
import asyncio
import os
from collections import Counter
from pathlib import Path

from Backend.changfeng.main import Settings
from Backend.intent.llm import TextModelRecognizer
from Backend.intent.service import recognize_intent
from Backend.performance import measure_turn
from Backend.text_model import TextModelClient, TextModelSettings

from .archive import ROOT, digest, require
from .campaign import write_record
from .cases import verified
from .holdout import model_versions, source_hash
from .intent_batch import BASE_MODEL, request


def cases():
    rows = [r for r in verified() if r["split"] == "development" and r["kind"] == "business"
            and r["topic"] in {"学生信息", "制度"}]
    require(len(rows) == 18, "开发集发生变化")
    return rows


def check(row, result):
    mode = row["mode"]
    tasks = result.tasks
    if result.status != "matched" or result.unrecognized_parts or result.clarification:
        return "incomplete"
    if mode in {"profile", "grad"}:
        if mode == "profile":
            name = row["judge"]["facts"][0].split("，")[0]
            domain = "student_lookup"
        else:
            name = row["text"].split("本科")[0].split("离毕业")[0]
            domain = "academic_review"
        require(name in row["text"] and 2 <= len(name) <= 4, "姓名锚点缺失")
        if len(tasks) != 1 or tasks[0].intent != domain:
            return "domain"
        if tasks[0].known_fields.get("student_name") != name or tasks[0].subject_ref:
            return "subject"
        if mode == "grad" and tasks[0].known_fields.get("academic_focus") != "graduation_gap":
            return "focus"
        return "pass"
    if not tasks or any(t.intent != "policy_lookup" or not t.known_fields.get("policy_topic")
                        or t.known_fields.get("student_name") or t.subject_ref for t in tasks):
        return "domain"
    if mode in {"awardA", "awardB"}:
        return "pass" if len(tasks) == 1 and not ({"major", "enroll_year"} & tasks[0].known_fields.keys()) else "scope"
    years = sorted(y for y in ("2022", "2023", "2024") if y in row["text"])
    if any(t.known_fields.get("major") not in {"计科", "计算机", "计算机科学与技术"} for t in tasks):
        return "major"
    if years:
        return "pass" if sorted(t.known_fields.get("enroll_year", "") for t in tasks) == years else "years"
    return "pass" if len(tasks) == 1 and "在用" in tasks[0].known_fields["policy_topic"] and (
        "enroll_year" not in tasks[0].known_fields) else "versions"


async def run(folder):
    require(Settings().env == "dev" and folder.resolve().parent.parent == (ROOT / "var").resolve()
            and not (folder.parent / "SHA256SUMS").exists(), "须新建开发目录")
    rows = cases()
    plan = dict(bank=digest(rows), source=source_hash(), models=model_versions())
    folder.mkdir(mode=0o700)
    client = TextModelClient(TextModelSettings(model=BASE_MODEL, reasoning_effort="none"),
                             24, stage="intent", ollama_num_ctx=32768, ollama_keep_alive=600)
    records = []
    try:
        await client.warmup()
        for i, row in enumerate(rows, 1):
            req = request(row)
            with measure_turn(req.request_id) as metrics:
                result = await recognize_intent(req, model=TextModelRecognizer(client))
            records.append(dict(index=i, topic=row["topic"], status=result.status, outcome=check(row, result),
                                metrics=metrics.intent, calls=len(metrics.calls)))
        require(plan["source"] == source_hash() and plan["models"] == model_versions(), "版本变更")
        write_record(folder / "results.json", dict(token=digest(plan), plan=plan, records=records))
        print("范围识别", Counter(r["outcome"] for r in records))
    finally:
        await client.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    os.umask(0o077)
    asyncio.run(run(parser.parse_args().folder))
