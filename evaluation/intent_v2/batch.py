"""Replay reviewed synthetic prompts through the configured intent client.

No student data service or chat DB is opened here. Chat delivery is checked
separately. Keep only closed vocabulary labels, per-case subject ordinals
and timings in the observation file.
"""

import argparse
import asyncio
import hashlib
import json
import logging
import time
from pathlib import Path

from Backend.changfeng.memory import MemoryManager
from Backend.common.config import Settings
from Backend.common.model_policy import guard_client, intent_projection
from Backend.common.models import ApprovedReply, PublishedTurn
from Backend.intent.diagnostics import observe_failures
from Backend.intent.llm import TextModelRecognizer
from Backend.intent.models import IntentRequest, IntentSnapshot
from Backend.intent.service import recognize_intent
from Backend.performance import measure_turn
from Backend.text_model import TextModelClient, TextModelSettings

BANK = Path(__file__).parents[1] / "var/sealed/iv2-20261223"
HASHES = {
    "novel": "2fe0e64f3c85e9070489043a0746e417782ddf310894f6ce551a8d46d7d46f97",
    "tasks": "1920a0d85a0d5bba71e4963b377b116f972c1affcaf5fa493a7369bd768526fa",
    "service": "838915a40f2e1940d44bb65696e21e78fcb48e49c2af81c5ae50619be20d7dcc",
}
PERIODS = ("本学期", "上学期", "下学期", "今天", "本周", "在校期间")


def read_cases(part, digest=None):
    data = (BANK / (part + ".jsonl")).read_bytes()
    if hashlib.sha256(data).hexdigest() != (digest or HASHES[part]):
        raise ValueError("题库指纹不一致")
    return [json.loads(line) for line in data.splitlines()]


def config():
    s = Settings()
    if not (
        s.env == "dev"
        and s.auth_mode == "mock"
        and s.intent_preview
        and s.intent_model_enabled
        and not s.intent_model_first
        and s.reply_model_enabled
        and s.review_provider == "ollama"
        and s.text_model == "qwen3.6:35b"
        and s.review_ollama_model == "qwen3guard:0.6b"
    ):
        raise ValueError("请检查开发环境、Mock 身份及模型配置")
    return s


def names(case):
    # Ordinal comparison only. Never give expected names to the recognizer.
    return list(
        dict.fromkeys(
            task.split("/")[1]
            for t in case["turns"]
            for task in t["expect"].split("+")
            if "/" in task and task.split("/")[1] not in ("", "own", "previous")
        )
    )


def describe(result, people, refs=None):
    ids = [t.id for t in result.tasks]
    tasks = []
    for t in result.tasks:
        name = t.known_fields.get("student_name") or (refs or {}).get(t.subject_ref, t.subject_ref)
        if t.session_query:
            name = t.session_query.name
        period = t.known_fields.get("time_range")
        tasks.append(
            {
                "intent": t.intent,
                "target": t.target,
                "who": (people.index(name) if name in people else -1) if name else None,
                "when": period if not period or period in PERIODS else "other",
                "fields": sorted(t.query.requested_fields) if t.query else [],
                "waiting": sorted(t.missing_fields),
                "scope": t.query.scope if t.query else None,
                "op": t.session_query.operation if t.session_query else None,
                "pos": t.session_query.turn if t.session_query else None,
                "topic": t.session_query.topic if t.session_query else None,
                "history": t.history_query.model_dump(exclude_none=True) if t.history_query else None,
                "deps": [ids.index(d) if d in ids else -1 for d in t.depends_on],
            }
        )
    c = result.clarification
    pending = c.pending if c else None
    return {
        "tasks": tasks,
        "status": result.status,
        "path": result.path,
        "rule": result.rule_state,
        "issue": result.issue,
        "relation": result.context_relation,
        "gaps": result.unrecognized_parts,
        "missing": sorted(c.missing_fields) if c else [],
        "clarify": bool(c),
        "kind": pending.kind if pending else None,
        "options": list(pending.options) if pending else [],
    }


def client_for(s):
    opts = TextModelSettings(model=s.text_model)
    if s.text_model_reasoning_effort is not None:
        opts.reasoning_effort = s.text_model_reasoning_effort
    client = TextModelClient(
        opts,
        s.intent_model_timeout_seconds,
        stage="intent",
        ollama_num_ctx=s.ollama_text_num_ctx,
        ollama_keep_alive=s.ollama_keep_alive_seconds,
    )
    guard_client(client.client, s.model_policy_file, "intent")
    return client


def advance(snapshot, plan, refs):
    """Component test only. Simulate successful single-subject authorization.

    Carry the actual predicted plan forward, never substitute a gold prefix.
    No answer model or real student record is used to build this snapshot.
    """
    if plan.status in ("unavailable", "out_of_scope"):
        return IntentSnapshot(), None
    question = plan.clarification
    if question and question.repeat:
        return snapshot, "pending"
    waiting = [t for t in plan.tasks if t.missing_fields]
    personal = [t for t in plan.tasks if t.query and t.query.scope in ("named_student", "current_student")]
    resolved = set()
    for t in personal:
        if name := t.known_fields.get("student_name"):
            ref = next((k for k, v in refs.items() if v == name), f"sim-{len(refs)}")
            refs[ref] = name
            resolved.add(ref)
        elif t.subject_ref:
            resolved.add(t.subject_ref)
    state = MemoryManager.task_update(
        snapshot,
        subject_ref=next(iter(resolved)) if len(resolved) == 1 else None,
        student_tasks=personal,
        waiting=waiting,
        choice=question.choice if question else None,
        last_policy=next((t for t in plan.tasks if t.intent == "policy_lookup"), None),
    )
    turn = PublishedTurn(
        status="needs_info" if question else "answered",
        session_update=state,
        approved_message="模拟输入",
        reply=ApprovedReply(message_id="approved", text="模拟回执"),
    )
    MemoryManager.capture(plan, snapshot, turn)
    updated = turn.session_update.intent_snapshot or IntentSnapshot()
    updated.source_turn_id = "previous"
    updated.reply_message_id = snapshot.reply_message_id if question else "approved"
    roster = None
    if question and set(question.missing_fields) & {"query_fields", "roster_scope"}:
        roster = "pending"
    elif not question and any(t.query and t.query.operation == "list" for t in plan.tasks):
        roster = "listed"
    return updated, roster


async def run_case(case, version, model):
    turns = []
    snapshot = IntentSnapshot()
    roster = None
    people = names(case)
    refs = {}
    for turn in case["turns"]:
        request = IntentRequest(
            request_id=case["id"],
            approved_message=turn["text"],
            session_snapshot=snapshot,
            roster_context=roster,
            routing_version=version,
        )
        with observe_failures() as failures, measure_turn(request.request_id) as perf:
            start = time.monotonic()
            r = await recognize_intent(request, model=model)
            ms = round(1000 * (time.monotonic() - start), 2)
        turns.append(
            dict(
                **describe(r, people, refs),
                ms=ms,
                calls=len(perf.calls),
                failures=[f.value for f in failures],
                outcomes=[c["outcome"] for c in perf.calls],
            )
        )
        if len(case["turns"]) > 1:
            snapshot, roster = advance(snapshot, r, refs)
    return {"id": case["id"], "version": version, "turns": turns}


async def run(part, path, workers, version=None):
    cases = read_cases(part)
    client = client_for(config())
    models = {v: intent_projection(TextModelRecognizer(client, semantic_routing=v == "v2")) for v in ("v1", "v2")}
    gate = asyncio.Semaphore(workers)
    try:
        with path.open("x", encoding="utf8") as out:

            async def pair(index, case):
                async with gate:
                    for v in (version,) if version else (("v1", "v2") if index % 2 else ("v2", "v1")):
                        row = await run_case(case, v, models[v])
                        print(json.dumps(row, separators=(",", ":")), file=out, flush=True)

            await asyncio.gather(*(pair(i, c) for i, c in enumerate(cases)))
    finally:
        await client.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("part", choices=("tasks", "novel"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--version", choices=("v1", "v2"))
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=3)
    parser.add_argument("--real", action="store_true", required=True)
    options = parser.parse_args()
    logging.disable(logging.CRITICAL)
    asyncio.run(run(options.part, options.path, options.workers, options.version))
