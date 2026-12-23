"""Check actual display and service selection for the academic field regressions."""
import argparse
import json
import logging
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from Backend.common.main import create_app

from .local import login, services, session
from .service import instrument, safe_row, send

LABELS = {"average_score": ("平均分",), "gpa": ("绩点",), "earned_credits": ("已获学分",),
          "absences": ("缺勤", "考勤数据未提供")}
SCENARIOS = [
    [("查看张晨的绩点", ["gpa"], "latest")],
    [("张晨的均分落在哪个数？", ["average_score"], "latest")],
    [("张晨本学期的已获学分", ["earned_credits"], "current")],
    [("张晨一共缺过几回课呀？", ["absences"], "latest")],
    [("张晨本学期的平均分", ["average_score"], "current"),
     ("不是本学期，是上学期", ["average_score"], "previous")],
    [("张晨和李欣悦的平均分", ["average_score", "average_score"], None)],
    [("张晨本学期的平均分和绩点", ["average_score", "gpa"], "current")],
]


def run(path):
    with path.open("x") as out, services() as isolated:
        cfg = isolated("v2")
        with TestClient(create_app(cfg)) as client, instrument() as state:
            login(client, cfg)
            for i, group in enumerate(SCENARIOS):
                url = session(client)
                for j, (text, fields, period) in enumerate(group):
                    payload = {"message": text, "client_message_id": uuid.uuid4().hex}
                    body = send(client, cfg, state, "restore", url, payload)
                    row = safe_row(state)
                    row["case"] = [i, j]
                    shown = {k for k, words in LABELS.items() if any(w in body for w in words)}
                    row["projection"] = set(fields) == shown
                    row["passed"] = bool(
                        row["projection"] and not row["errors"]
                        and row["status"] in ("answered", "partial")
                        and row.get("fields") == [[f] for f in fields]
                        and "overview" in row["reads"]
                        and (period is None or row.get("period") == period and row.get("same_subject"))
                        and (i != 5 or row["reads"].count("overview") == body.count("平均分") == 2)
                    )
                    print(json.dumps(row), file=out, flush=True)
                    state.clear()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--real", action="store_true", required=True)
    logging.disable(logging.CRITICAL)
    run(parser.parse_args().path)
