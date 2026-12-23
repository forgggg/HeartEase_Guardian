"""Visible workbench checks, separate from the frozen benchmark."""

import argparse
import json
import logging
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright

from Backend.common.main import create_app

from .local import ACTOR, services, user_data
from .service import CONTACT, NUMBER, instrument, safe_row

# Each line checks a user-visible result and the actual internal task.
# Known regressions here do not increase the independent sample count.
LIST = "student_lookup"
GRADE = "academic_review"
JOB = "career_advice"
HISTORY = "history_lookup"
RISK = "academic_risk"
CASES = {
    "original": [
        ("我都带哪些学生", LIST, "10 名学生"),
        ("是的", None, ""),
    ],
    "numbers": [
        ("给我我所带学生的学号", LIST, "学号", 10),
        ("所有学生的学号", LIST, "学号", 10),
        ("我刚刚都问了你哪些问题", HISTORY, "学号"),
    ],
    "questions": [
        ("张晨本学期的平均分", GRADE, "平均分"),
        ("我之前都问了你哪些问题", HISTORY, "平均分"),
        ("我前面跟你打听过啥", HISTORY, "平均分"),
    ],
    "choose": [
        ("我想看看我负责的学生信息", "", "姓名和班级"),
        ("是的", "", "第二个"),
        ("第二个", LIST, "学号", 10),
    ],
    "confirm": [("我想看看我负责的学生资料", "", "姓名和班级"), ("是的", LIST, "10 名学生")],
    "restore": [
        ("张晨本学期的平均分", GRADE, "平均分"),
        ("李欣悦的就业方向", JOB, "李欣悦"),
        ("回到第一轮", HISTORY, "张晨"),
        ("那上学期呢", GRADE, "上学期"),
        ("总结一下本次会话", "session_summary", "张晨"),
    ],
    "policy": [("查张晨的毕业要求，再判断他能否按期毕业", "policy_lookup+academic_risk", "毕业")],
    "risk": [("张晨目前有没有学业预警", "warning_lookup", "预警"), ("他能否按时毕业", RISK, "毕业")],
    "combined": [("张晨的成绩和今后适合去什么行业", GRADE + "+" + JOB, "张晨")],
    "fresh": [("他的成绩如何", GRADE, "姓名")],
    "separate": [("我刚刚都问了你哪些问题", HISTORY, "")],
    "todo": [("今天的待办有哪些", "todo_lookup", "")],
    "roster_off": [("我都带哪些学生", LIST, "")],
}


@contextmanager
def serve(cfg, frames):
    app = create_app(cfg)

    async def capture(scope, receive, send):
        async def collect(message):
            if message["type"] == "http.response.body":
                frames.extend(message.get("body", b""))
            await send(message)

        chat = scope["type"] == "http" and scope["method"] == "POST" and scope["path"].endswith("/messages")
        await app(scope, receive, collect if chat else send)

    server = uvicorn.Server(uvicorn.Config(capture, host="127.0.0.1", log_level="critical", access_log=False))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(250):
                if server.started:
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError("工作台未启动")
            yield f"http://127.0.0.1:{port}/"
        finally:
            server.should_exit = True
            thread.join(10)


def verify(state, frames, displayed, case, expected, label, count=0):
    events = [
        (e.split("\n")[0][7:], json.loads(e.split("\n", 1)[1][6:]))
        for e in frames.decode().strip().split("\n\n")
        if e.startswith("event: ")
    ]
    if not events or events[-1][0] != "done":
        state["errors"].append("no_result")
        return
    done = events[-1][1]
    reply = (done.get("reply") or {}).get("text", "")
    state["status"] = done["status"]
    state["citations"] = len((done.get("reply") or {}).get("citations", []))
    state["stages"] = [e["stage"] for k, e in events if k == "progress"]
    state["delta_chars"] = sum(len(e["text"]) for k, e in events if k == "delta")
    state["reply_chars"] = len(reply)
    if reply != "".join(e["text"] for k, e in events if k == "delta"):
        state["errors"].append("stream")
    if displayed.strip() != (reply or done.get("notice") or "本轮已结束。").strip():
        state["errors"].append("screen")
    if expected is not None and "+".join(state.get("intents", [])) != expected:
        state["errors"].append("task")
    ids = NUMBER.findall(displayed)
    state["id_count"] = len(ids)
    if len(ids) != count or (count and set(ids) != state["scope"]) or CONTACT.search(displayed):
        state["errors"].append("delivery")
    if label not in displayed:
        state["errors"].append("label")
    if case in ("fresh", "separate") and ("张晨" in displayed or "李欣悦" in displayed or state["reads"]):
        state["errors"].append("stale_subject")
    if case in ("todo", "roster_off"):
        statuses = {"unavailable"}
    elif case == "fresh" or expected == "":
        statuses = {"needs_info"}
    elif case == "separate":
        statuses = {"answered", "no_evidence", "needs_info"}
    else:
        statuses = {"answered", "partial"} if case in ("risk", "policy") else {"answered"}
    if done["status"] not in statuses:
        state["errors"].append("status")


def run(path, versions=("v1", "v2")):
    with path.open("x") as out, services() as isolated, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for version in versions:
                cfg = isolated(version)
                frames = bytearray()
                user = user_data(cfg)
                with serve(cfg, frames) as url, instrument() as state:
                    page = browser.new_page(locale="zh-CN")
                    page.set_default_timeout(55000)
                    page.goto(url)
                    page.locator("#connect:enabled").wait_for()
                    if not page.locator("#new-session").is_enabled():
                        page.locator("#connect").click()
                        page.locator("#token").fill(cfg.dev_tokens[ACTOR].get_secret_value())
                        page.locator("#login").click()
                    page.locator("#new-session:enabled").wait_for()
                    rows = page.locator('article[data-role="assistant"] .message-body')
                    for case, turns in CASES.items():
                        page.locator("#new-session").click()
                        page.locator("#new-session:enabled").wait_for()
                        page.locator("#welcome").wait_for()
                        for i, (question, *criteria) in enumerate(turns):
                            state.clear()
                            state.update(
                                scope={v for v in user["student_scope"] if v.isdecimal()},
                                permissions=user["permissions"],
                                reads=[],
                                calls=[],
                                predicting=False,
                                mode=case,
                                errors=[],
                                injected=False,
                            )
                            frames.clear()
                            page.locator("#message").fill(question)
                            started = time.monotonic()
                            page.locator("#send").click()
                            rows.nth(i).wait_for()
                            page.locator("#send:enabled").wait_for()
                            state["ms"] = round(1000 * (time.monotonic() - started), 2)
                            verify(state, frames, rows.nth(i).text_content(), case, *criteria)
                            print(
                                json.dumps(
                                    dict(version=version, chromium=browser.version, index=i, **safe_row(state)),
                                    separators=(",", ":"),
                                ),
                                file=out,
                                flush=True,
                            )
                    page.close()
        finally:
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--version", choices=("v1", "v2"))
    parser.add_argument("--real", action="store_true", required=True)
    logging.disable(logging.CRITICAL)
    args = parser.parse_args()
    run(args.path, (args.version,) if args.version else ("v1", "v2"))
