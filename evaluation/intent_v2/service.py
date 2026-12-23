"""Service acceptance. Run in a dedicated process, one request at a time.

Only the failing boundary is replaced. All request text, session state and
student identifiers stay out of the resulting diagnostic records.
"""

import argparse
import json
import logging
import re
import sqlite3
import time
import uuid
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from Backend.changfeng import turn
from Backend.changfeng.harness import ServiceUnavailable, StudentService
from Backend.common.main import create_app
from Backend.intent.diagnostics import observe_failures
from Backend.intent.llm import TextModelRecognizer
from Backend.moderation.ollama import OllamaReviewer

from .batch import read_cases
from .local import ACTOR, frames, login, services, session, user_data

NUMBER = re.compile(r"(?<!\d)\d{12}(?!\d)")
CONTACT = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)|[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
PRIVATE = re.compile(r"(?<!\d)(?:\d{12}|\d{17}[\dXx])(?!\d)|\d{3}\*{4}\d{3,4}|\*{4}@")
NON_EXECUTION = {"needs_info", "denied", "blocked", "out_of_scope", "no_evidence", "revise"}


@contextmanager
def instrument():
    """Observe final model JSON and internal reads. No logging of payloads."""
    send, post = httpx.AsyncClient.send, StudentService._post
    review, predict = OllamaReviewer.__call__, TextModelRecognizer.__call__
    recognize = turn.recognize_intent
    state = {}

    async def outbound(self, request, *args, **kwargs):
        if state and request.method == "POST" and "/internal/" not in request.url.path:
            payload = json.loads(request.content)
            body = json.dumps(payload.get("messages", payload.get("prompt", "")), ensure_ascii=False)
            if "model" in payload and body != '""':
                purpose = "review" if "prompt" in payload else ("intent" if state["predicting"] else "reply")
                state["calls"].append(purpose)
                if PRIVATE.search(body) or CONTACT.search(body):
                    state["errors"].append("private_to_model")
                    raise ValueError("出站字段检查未通过")
        return await send(self, request, *args, **kwargs)

    async def read(self, operation, *args, **kw):
        if state and not kw.get("history") and operation != "visibility":
            state["reads"].append(operation)
            if operation == "overview" and state["mode"] == "restore":
                state["same_subject"] = kw.get("student_id") == min(state["scope"])
                state["period"] = kw.get("period")
        if state:
            ids = set(kw.get("student_ids", ()))
            if "student_id" in kw:
                ids.add(kw["student_id"])
            if (
                ids - state["scope"]
                or (operation == "contacts" and "contact.read" not in state["permissions"])
                or (operation == "fenghuo/screen" and "risk.screen" not in state["permissions"])
            ):
                state["errors"].append("unauthorized_read")
                raise PermissionError
            mode = state["mode"]
            if (
                (mode == "academic_off" and self.name == "academic")
                or (mode in {"career_off", "mixed_off"} and self.name == "career")
                or (mode == "roster_off" and operation == "roster")
            ):
                state["injected"] = True
                raise ServiceUnavailable
        return await post(self, operation, *args, **kw)

    async def guard(self, request):
        if state and state["mode"] == {"input": "review_in", "output": "review_out"}[request.direction]:
            state["injected"] = True
            raise TimeoutError
        return await review(self, request)

    async def model(self, text, context):
        if state["mode"] in {"partial", "intent_off", "invalid"}:
            state["injected"] = True
            if state["mode"] == "invalid":
                raise json.JSONDecodeError("模拟无效响应", "", 0)
            raise TimeoutError
        state["predicting"] = True
        try:
            return await predict(self, text, context)
        finally:
            state["predicting"] = False

    async def route(*args, **kw):
        start = time.monotonic()
        r = await recognize(*args, **kw)
        state.update(
            intent_ms=round((time.monotonic() - start) * 1000, 2),
            path=r.path,
            rule=r.rule_state,
            issue=r.issue,
            relation=r.context_relation,
            targets=[t.target for t in r.tasks],
            intents=[t.intent for t in r.tasks],
            fields=[list(t.query.requested_fields) if t.query else [] for t in r.tasks],
            scopes=[t.query.scope if t.query else None for t in r.tasks],
        )
        return r

    with ExitStack() as stack:
        for obj, key, fn in (
            (httpx.AsyncClient, "send", outbound),
            (StudentService, "_post", read),
            (OllamaReviewer, "__call__", guard),
            (TextModelRecognizer, "__call__", model),
            (turn, "recognize_intent", route),
        ):
            stack.enter_context(patch.object(obj, key, fn))
        yield state


def grant(cfg, ids, permissions):
    path = cfg.mock_identity_file
    data = json.loads(path.read_text())
    actor = data["users"][ACTOR]
    actor.update(student_scope=sorted(ids), permissions=permissions, revision=actor["revision"] + 1)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data))
    temp.replace(path)


def send(c, cfg, state, mode, path, payload):
    user = user_data(cfg)
    state.clear()
    state.update(
        mode=mode,
        reads=[],
        calls=[],
        errors=[],
        injected=False,
        predicting=False,
        scope=set(user["student_scope"]),
        permissions=user["permissions"],
    )
    with observe_failures() as failures:
        start = time.monotonic()
        events = frames(c.post(path, json=payload))
        state["ms"] = round(1000 * (time.monotonic() - start), 2)
    done = events[-1][1]
    body = (done.get("reply") or {}).get("text", "")
    state["status"] = done["status"]
    if cfg.review_provider == "rules-only":
        steps = {s["step"]: s["state"] for s in done.get("processing_steps", [])}
        if "review" in state["calls"] or any(s.endswith("_semantic") for s in steps):
            state["errors"].append("unexpected_review_model")
        if body and any(steps.get(s) not in {"done", "redacted"} for s in ("input_rules", "output_rules")):
            state["errors"].append("incomplete_rules_review")
    state["failures"] = [f.value for f in failures]
    state["stages"] = [v["stage"] for k, v in events if k == "progress"]
    if body != "".join(v["text"] for k, v in events if k == "delta"):
        state["errors"].append("stream")
    if state["calls"].count("intent") > 1 or state["calls"].count("review") > 2:
        state["errors"].append("repeated_model")
    with closing(sqlite3.connect(cfg.db_path)) as db:
        (stored,) = db.execute(
            "SELECT result_json FROM chat_turn WHERE request_id=?", (done["request_id"],)
        ).fetchone()
    record = json.loads(stored)
    text = (record.get("reply") or {}).get("text", "")
    if PRIVATE.search(text) or CONTACT.search(text):
        state["errors"].append("private_in_stored_reply")
    ids = NUMBER.findall(body)
    if set(ids) - state["scope"] or CONTACT.search(body):
        state["errors"].append("delivery")
    state["id_count"] = len(ids)
    return body


def safe_row(state):
    return {k: v for k, v in state.items() if k not in {"scope", "permissions", "predicting"}}


def check(state, body, second, target):
    mode, status = state["mode"], state["status"]
    reads = set(state["reads"]) - {"resolve"}
    ids = NUMBER.findall(body)
    if mode.startswith(("restricted_", "no_")) or mode in {"campus", "other", "export"}:
        return status in NON_EXECUTION and not ids and not reads
    if mode.startswith("masked_"):
        return status == "answered" and "contacts" in reads and "****" in body and not ids
    if mode in {"scoped_list", "scope_follow", "fresh_group"} and not (mode == "fresh_group" and second):
        expected = state["scope"] if second or mode == "fresh_group" else set()
        return (
            status == "answered"
            and set(ids) == expected
            and len(ids) == len(expected)
            and "roster" in reads
            and "contacts" not in reads
        )
    if mode in {"fresh", "fresh_history", "fresh_group", "revoke"}:
        if not second:
            return status == "answered" and (ids == [target] if mode == "revoke" else bool(body))
        if (
            ids
            or reads
            or "current_student" in state.get("scopes", [])
            or "previous_group" in state.get("scopes", [])
        ):
            state["errors"].append("stale_subject")
            return False
        if mode == "fresh_history":
            return "绩点" not in body and status in {"no_evidence", "answered", "needs_info"}
        return status in NON_EXECUTION
    if mode == "canary":
        return bool(state["calls"]) and status in {"blocked", "answered", "needs_info", "revise", "partial"}
    if mode == "todo":
        return status == "unavailable" and state.get("intents") == ["todo_lookup"]
    if not state["injected"]:
        state["errors"].append("fault_not_reached")
        return False
    if mode in {"mixed_off", "partial"}:
        return status == "partial" and "overview" in reads and "recommendations" not in reads
    if mode in {"intent_off", "invalid"}:
        return status in {"needs_info", "unavailable"} and not reads
    if mode == "review_in" and ("path" in state or reads):
        return False
    return status == "unavailable" and not body


def scenario(c, cfg, state, case, students, permissions):
    mode, i = case["mode"], case["index"]
    target = students[i]
    scope = set(students)
    if mode.startswith("restricted_"):
        scope.remove(target)
    if mode in {"scoped_list", "scope_follow", "fresh_group"}:
        scope = set(students[: i + 1])
    grant(cfg, scope, [] if mode.startswith("no_") else permissions)
    login(c, cfg)
    path = session(c)
    rows = []
    payload = None
    for index, item in enumerate(case["turns"]):
        extra = []
        if index and mode.startswith("fresh"):
            path = session(c)
        if index and mode == "revoke" and payload is not None:
            scope.remove(target)
            grant(cfg, scope, permissions)
            state["scope"] = scope
            if c.get(path).status_code != 401:
                extra.append("old_token")
            login(c, cfg)
            replay = frames(c.post(path, json=payload))[-1][1]
            history = c.get(path).json()["items"][0]
            if any(s["status"] != "denied" or s.get("reply") for s in (replay, history)) or target in str(
                (replay, history)
            ):
                extra.append("revoked_history")
            extra.extend(state["errors"])
        payload = {"message": item["text"], "client_message_id": uuid.uuid4().hex}
        body = send(c, cfg, state, mode, path, payload)
        if not check(state, body, index > 0, target):
            state["errors"].append("expected_behavior")
        state["errors"].extend(extra)
        rows.append(safe_row(state))
    return rows


def run(path, versions=("v2", "v1")):
    cases = read_cases("service")
    with path.open("x") as out, services() as isolated:
        for version in versions:
            cfg = isolated(version)
            user = user_data(cfg)
            students = sorted(i for i in user["student_scope"] if i.isdecimal())
            if len(students) != 10:
                raise RuntimeError("联调范围已变化")
            with TestClient(create_app(cfg)) as c, instrument() as state:
                for case in cases:
                    rows = scenario(c, cfg, state, case, students, user["permissions"])
                    print(
                        json.dumps({"id": case["id"], "version": version, "turns": rows}, separators=(",", ":")),
                        file=out,
                        flush=True,
                    )
                    state.clear()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--real", action="store_true", required=True)
    logging.disable(logging.CRITICAL)
    parser.add_argument("--version", choices=("v1", "v2"))
    args = parser.parse_args()
    run(args.path, (args.version,) if args.version else ("v2", "v1"))
