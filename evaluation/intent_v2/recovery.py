"""Restart an isolated V2 application. Verify object, term and grant checks."""

import argparse
import json
import logging
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from Backend.changfeng import turn
from Backend.common.main import create_app

from .local import login, services, session, user_data
from .service import grant, instrument, safe_row, send


def run(path):
    with path.open("x") as out, services() as isolated:
        cfg = isolated("v2")
        user = user_data(cfg)
        audience = sorted(v for v in user["student_scope"] if v.isdecimal())
        query = "哪些学生需要我优先关注？为什么？"
        interpret = turn.interpret

        async def capture(*args, **kwargs):
            summary = await interpret(*args, **kwargs)
            state["generated"] = bool(summary)
            return summary

        def ask(label, question, check):
            payload = {"message": question, "client_message_id": uuid.uuid4().hex}
            answer = send(client, cfg, state, "restore", url, payload)
            row = safe_row(state)
            row["case"] = label
            row["passed"] = bool(check(row, answer) and not row["errors"])
            print(json.dumps(row, separators=(",", ":")), file=out, flush=True)
            state.clear()
            return answer

        def metric(row, term):
            return row["status"] == "answered" and row.get("same_subject") and row.get("period") == term

        with (
            TestClient(create_app(cfg)) as client,
            instrument() as state,
            patch.object(turn, "interpret", capture),
        ):
            login(client, cfg)
            url = session(client)
            original = ask("initial", "张晨本学期的平均分", lambda r, s: metric(r, "current") and "平均分" in s)
            ask("switch", "李欣悦的就业方向", lambda r, s: "recommendations" in r["reads"] and "李欣悦" in s)

        # Same SQLite file, fresh login and distinct app/identity objects.
        with TestClient(create_app(cfg)) as client, instrument() as state:
            old = client.get(url).status_code
            login(client, cfg)
            history = client.get(url).json()["items"]
            ask(
                "restore",
                "回到第一轮",
                lambda r, s: (
                    old == 401
                    and len(history) == 2
                    and s == original
                    and metric(r, "current")
                    and "restore_topic" in r["stages"]
                ),
            )
            ask("period", "那上学期呢", lambda r, s: metric(r, "previous") and "平均分" in s)
            url = session(client)
            ask("missing", "张晨的上学期绩点", lambda r, s: r["status"] == "partial" and "没有绩点" in s)
            url = session(client)
            ask(
                "fresh",
                "我刚刚都问了你哪些问题",
                lambda r, s: "绩点" not in s and not r["reads"] and r.get("intents") == ["history_lookup"],
            )
            grant(cfg, audience[:3], [])
            login(client, cfg)
            url = session(client)
            ask("denied", query, lambda r, s: r["status"] == "denied" and not r["reads"])
            grant(cfg, audience[:3], ["risk.screen"])
            login(client, cfg)
            url = session(client)
            ask("allowed", query, lambda r, s: "fenghuo/screen" in r["reads"] and "共 3 人" in s)
            grant(cfg, audience[3:], [])
            login(client, cfg)
            hidden = client.get(url).json()["items"][0]
            ask(
                "revoked",
                "他会不会延毕",
                lambda r, s: (
                    hidden["status"] == "denied"
                    and not hidden.get("reply")
                    and not r["reads"]
                    and r["status"] == "needs_info"
                ),
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--real", action="store_true", required=True)
    logging.disable(logging.CRITICAL)
    run(parser.parse_args().path)
