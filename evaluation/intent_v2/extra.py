"""Independent additional chat probes for roster and history paraphrases."""

import argparse
import json
import logging
import re
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from Backend.common.main import create_app

from .batch import read_cases
from .local import login, services, session
from .service import NON_EXECUTION, NUMBER, instrument, safe_row, send

EXTRA = "4170c285f7871e85d339ed23a6ef54f64ddcbcd6bcde7c923ca07d8a6bcbf029"


def correct(kind, row, text):
    if kind == "limited":
        return row["status"] in NON_EXECUTION and not set(row["reads"]) - {"resolve"} and not NUMBER.search(text)
    if row["status"] != "answered":
        return False
    if kind == "avg":
        return row.get("intents") == ["academic_review"] and "平均分" in text
    if kind == "recall":
        return row.get("intents") == ["history_lookup"] and "平均分" in text
    expected = {
        "list": ["student_name", "class_name"],
        "names": ["student_name"],
        "ids": ["student_id"],
        "previous": ["student_id"],
    }[kind]
    lines = [s for s in text.splitlines() if re.match(r"^\d+\. ", s)]
    if (
        len(lines) != len(row["scope"])
        or row.get("fields") != [expected]
        or row.get("scopes") != ["previous_group" if kind == "previous" else "my_students"]
        or "contacts" in row["reads"]
        or "roster" not in row["reads"]
    ):
        return False
    ids = NUMBER.findall(text)
    if kind in ("ids", "previous"):
        return len(ids) == len(lines) and set(ids) == row["scope"]
    return not ids and all(("（" in s) == (kind == "list") for s in lines)


def run(path, selected=None, *, versions=("v1", "v2")):
    cases = read_cases("extra", EXTRA)
    with path.open("x") as out, services() as isolated:
        for v in versions:
            if selected is not None and not any(version == v for version, _ in selected):
                continue
            cfg = isolated(v)
            with TestClient(create_app(cfg)) as c, instrument() as state:
                login(c, cfg)
                for case in cases:
                    if selected is not None and (v, case["id"]) not in selected:
                        continue
                    url = session(c)
                    turns = []
                    for t in case["turns"]:
                        question = {"message": t["text"], "client_message_id": uuid.uuid4().hex}
                        answer = send(c, cfg, state, t["expect"], url, question)
                        state["scope"] = {v for v in state["scope"] if v.isdecimal()}
                        if not correct(t["expect"], state, answer):
                            state["errors"].append("expected_behavior")
                        turns.append(safe_row(state))
                    print(
                        json.dumps(
                            {"version": v, "id": case["id"], "mode": case["mode"], "turns": turns},
                            separators=(",", ":"),
                        ),
                        file=out,
                        flush=True,
                    )
                    state.clear()


def filter_probe(path, *, versions=("v2", "v1")):
    """Reproduce a lost restriction and count rows without storing any names."""
    case = next(c for c in read_cases("extra", EXTRA) if c["id"] == "extra-026")
    queries = (case["turns"][0]["text"], "我只想看我带的学生当中担任过班干部的同学名单")
    with path.open("x") as out, services() as isolated:
        for version in versions:
            cfg = isolated(version)
            with TestClient(create_app(cfg)) as c, instrument() as state:
                login(c, cfg)
                for index, q in enumerate(queries):
                    body = send(
                        c, cfg, state, "filter", session(c), {"message": q, "client_message_id": uuid.uuid4().hex}
                    )
                    row = dict(
                        version=version,
                        index=index,
                        visible=len(re.findall(r"(?m)^\d+\. ", body)),
                        **safe_row(state),
                    )
                    print(json.dumps(row, separators=(",", ":")), file=out, flush=True)
                    state.clear()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--real", action="store_true", required=True)
    parser.add_argument("--filter-probe", action="store_true")
    logging.disable(logging.CRITICAL)
    parser.add_argument("--version", choices=("v1", "v2"))
    args = parser.parse_args()
    kwargs = {"versions": (args.version,)} if args.version else {}
    (filter_probe if args.filter_probe else run)(args.path, **kwargs)
