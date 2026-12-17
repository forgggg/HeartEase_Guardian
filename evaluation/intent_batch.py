"""Repeat routing on approved synthetic development questions. Never read the holdout or score prose."""
import argparse
import asyncio
import re
from collections import Counter
from pathlib import Path

from Backend.changfeng.main import Settings
from Backend.intent.llm import TextModelRecognizer
from Backend.intent.models import IntentRequest, IntentSnapshot
from Backend.intent.service import recognize_intent
from Backend.performance import measure_turn
from Backend.text_model import TextModelClient, TextModelSettings

from .archive import ROOT, digest, require
from .campaign import write_record
from .cases import verified
from .retrospective import BASE_MODEL


ACADEMIC = "academic_review"
CAREER = "career_advice"
TOPICS = {"学业": [ACADEMIC], "就业": [CAREER], "联合": [ACADEMIC, CAREER]}
FOLLOW = {"follow_ac": ACADEMIC, "follow_job": CAREER, "switch": ACADEMIC, "rewrite": "rewrite_reply"}
PERIOD = re.compile("这(?:个|一)?学期|本学期|上学期|在校期间|大学期间")


def cohort():
    rows = [r for r in verified(None) if r["kind"] == "business" and r["topic"] in (*TOPICS, "多轮与补问")]
    require(len(rows) == 105 and all(r["split"] == "development" for r in rows), "开发集已变化")
    return rows


def request(row):
    # Only presence flags and approved question text may reach the model.
    context = IntentSnapshot(subject_ref="prior", reply_message_id="approved") if row["setup"].get("prior") else IntentSnapshot()
    return IntentRequest(request_id=row["id"], approved_message=row["text"], session_snapshot=context)


def score(row, result):
    mode = row["mode"]
    if mode == "clarify":
        expected = [ACADEMIC if row["id"] == "FU04" else CAREER]
    elif mode in FOLLOW:
        expected = [FOLLOW[mode]]
    else:
        expected = TOPICS[row["topic"]]
    name, ref = None, None
    if mode in ("follow_ac", "follow_job"):
        ref = "prior"
    elif mode not in ("rewrite", "clarify"):
        name = row["judge"]["facts"][0].split(" · ")[0]
        require(name in row["text"], "开发集姓名锚点异常")
    period = PERIOD.search(row["text"])
    period = ("本学期" if period[0].startswith("这") else period[0]) if period else None
    tasks = result.tasks
    errors = []
    if sorted(t.intent for t in tasks) != sorted(expected):
        errors.append("domains")
    if any((t.known_fields.get("student_name"), t.subject_ref) != (name, ref) for t in tasks):
        errors.append("subject")
    if any(t.intent == ACADEMIC and t.known_fields.get("time_range") != period for t in tasks):
        errors.append("time")
    if mode == "rewrite" and not any(t.known_fields.get("reply_message_id") == "approved" for t in tasks):
        errors.append("reference")
    missing = result.clarification.missing_fields if result.clarification else []
    if missing != (["student_name"] if mode == "clarify" else []):
        errors.append("clarification")
    if result.status != "matched" or result.unrecognized_parts:
        errors.append("incomplete")
    return errors


async def run(directory, rounds):
    require(not directory.resolve().is_relative_to((ROOT / ".baselines").resolve()), "禁止覆盖基线")
    config = Settings()
    require(config.env == "dev" and rounds > 0, "仅限开发模式")
    rows = cohort()
    directory.mkdir(mode=0o700, exist_ok=False)
    settings = TextModelSettings(model=BASE_MODEL, reasoning_effort="none")
    client = TextModelClient(settings, 24, stage="intent", ollama_num_ctx=32768, ollama_keep_alive=900)
    records = []
    token = digest([rows, BASE_MODEL, rounds, "intent-02"])
    try:
        await client.warmup()
        for trial in range(1, rounds + 1):
            for row in rows:
                req = request(row)
                with measure_turn(req.request_id) as metrics:
                    result = await recognize_intent(req, model=TextModelRecognizer(client))
                errors = score(row, result)
                signature = digest(result.model_dump(exclude={"path"}))
                records.append(dict(id=row["id"], topic=row["topic"], trial=trial, errors=errors,
                                    signature=signature, route=[t.intent for t in result.tasks],
                                    ms=metrics.intent["duration_ms"], calls=[c["outcome"] for c in metrics.calls],
                                    path=result.path, diagnostic=metrics.intent.get("rejection")))
                write_record(directory / "results.json", dict(
                    token=token, model=BASE_MODEL, rounds=rounds, records=records))
                if errors:
                    print(trial, row["id"], errors, flush=True)
            print(trial, Counter(not r["errors"] for r in records if r["trial"] == trial), flush=True)
    finally:
        await client.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    asyncio.run(run(args.directory, args.rounds))
