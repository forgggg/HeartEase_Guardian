"""Replay the clarification cohort through the V2 API to test actual execution."""

import argparse
import json
import logging
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from Backend.common.main import create_app

from .batch import names, read_cases
from .local import login, services, session
from .score import expected
from .service import instrument, safe_row, send


def verdict(state, label, people):
    if label.startswith(("?", "!")):
        if state["reads"]:
            return "early_read"
        if state["status"] != "needs_info":
            return "no_prompt"
        return "cancelled" if label == "!cancel" else "clarified"
    goals = [expected(task, people) for task in label.split("+")]
    if state.get("intents") != [g["intent"] for g in goals]:
        return "intent"
    if [sorted(v) for v in state["fields"]] != [g["fields"] for g in goals]:
        return "fields"
    return state["status"]


def run(path, selected=None):
    cases = [c for c in read_cases("tasks") if c["group"] == "clarify"]
    with path.open("x") as out, services() as isolated:
        cfg = isolated("v2")
        with TestClient(create_app(cfg)) as c, instrument() as state:
            login(c, cfg)
            for case in cases:
                if selected is not None and ("v2", case["id"]) not in selected:
                    continue
                url = session(c)
                rows = []
                for t in case["turns"]:
                    payload = {"message": t["text"], "client_message_id": uuid.uuid4().hex}
                    send(c, cfg, state, "clarify", url, payload)
                    state["verdict"] = verdict(state, t["expect"], names(case))
                    state["should_ask"] = t["expect"].startswith("?")
                    rows.append(safe_row(state))
                print(
                    json.dumps({"id": case["id"], "version": "v2", "turns": rows}, separators=(",", ":")),
                    file=out,
                    flush=True,
                )
                state.clear()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--real", action="store_true", required=True)
    logging.disable(logging.CRITICAL)
    run(parser.parse_args().path)
