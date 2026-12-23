"""Replay ten synchronized waves against isolated loopback services using the dev Ollama settings."""
import argparse
import asyncio
import json
import os
import secrets
import sqlite3
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path
from subprocess import Popen, TimeoutExpired

import httpx

from scripts.update_latency_history import HISTORY, read_rows

ROOT = HISTORY.parents[2]
COUNSELORS = {"preview_teacher": "teacher_001", "peer": "teacher_003", "preview_teacher_limited": "teacher_004"}
WAVES = (
    ("M01", "A02", "C08"), ("A03", "C01", "M08"), ("C09", "M02", "A08"), ("M13", "M01", "M08"),
    ("C15", "C02", "C01"), ("A11", "A01", "A08"), ("M10", "C02", "A01"), ("C14", "A02", "M08"),
    ("M17", "M02", "C01"), ("M15", "C01", "M08"),
)


def serve():
    """Install timing hooks only in the isolated benchmark child, never in the regular server."""
    import uvicorn
    from Backend.changfeng import turn
    from Backend.changfeng.main import Settings, create_app
    from Backend.moderation.review import ContentReviewer

    config = Settings()
    if (config.env != "dev" or config.review_provider != "ollama" or config.intent_model_first
            or not config.intent_model_enabled or not config.reply_model_enabled or not config.ollama_text_num_ctx):
        raise ValueError("需要启用本地联调、Ollama 审核、规则优先的意图识别和长风解读")
    timing = Path(os.environ["QA_ROOT"]) / "timing-live.jsonl"

    def observe(operation, identify):
        async def measured(*args, **kwargs):
            rid, module = identify(args)
            start = time.monotonic_ns()
            try:
                return await operation(*args, **kwargs)
            finally:
                span = dict(request_id=rid, module=module, start_ns=start, end_ns=time.monotonic_ns())
                with timing.open("a") as f:
                    f.write(json.dumps(span) + "\n")
        return measured

    ContentReviewer.review = observe(ContentReviewer.review, lambda a: (a[1].request_id, a[1].direction + "_review"))
    turn.recognize_intent = observe(turn.recognize_intent, lambda a: (a[0].request_id, "intent"))
    turn.execute_service = observe(turn.execute_service, lambda a: (a[2].request_id, a[1][0].target))
    turn.interpret = observe(turn.interpret, lambda a: (a[3], "reply_model"))
    uvicorn.run(create_app(config), host="127.0.0.1", port=18100, access_log=False)


@contextmanager
def services(output, db, tokens):
    academic, career = secrets.token_hex(24), secrets.token_hex(24)
    processes = []
    with ExitStack() as stack:
        def start(name, cwd, settings, port):
            cmd = (["-c", "from scripts.benchmark_parallel import serve; serve()"] if name == "live" else
                   ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--no-access-log"])
            env = dict(os.environ, APP_ENV="dev", PYTHONPATH=str(ROOT), **settings)
            log = stack.enter_context((db.parent / f"{name}.log").open("w"))
            proc = Popen([sys.executable, *cmd], cwd=cwd, env=env, stdout=log, stderr=log)
            processes.append(proc)
            with httpx.Client(trust_env=False, timeout=1) as client:
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline and proc.poll() is None:
                    try:
                        if client.get(f"http://127.0.0.1:{port}/openapi.json").is_success:
                            return
                    except httpx.TransportError:
                        pass
                    time.sleep(.15)
            raise RuntimeError(f"{name} 启动失败，请核对本机端口 {port} 和联调环境")

        try:
            start("academic", ROOT/"Backend/xh", {
                "ACADEMIC_DATA_MODE": "auto", "ACADEMIC_HARNESS_TOKEN": academic,
                "VAR_DIR": str(db.parent/"academic"), "ACADEMIC_EXCEL_DIR": str(ROOT/"data/academic"),
            }, 18110)
            start("career", ROOT/"Backend/pc", {
                "DATA_MODE": "mock", "IDENTITY_MODE": "mock", "STORE_BACKEND": "json", "RECRUITMENT_BACKEND": "mock",
                "RECRUITMENT_AS_OF": "2026-05-01", "VAR_DIR": str(db.parent/"career"), "LOG_FILE": "",
                "CAREER_HARNESS_TOKEN": career,
            }, 18111)
            start("live", ROOT, {
                "CHANGFENG_AUTH_MODE": "dev_token",
                "QA_ROOT": str(output), "CHANGFENG_ENV": "dev", "CHANGFENG_DEV_TOKENS": json.dumps(tokens),
                "CHANGFENG_DB_PATH": str(db), "CHANGFENG_INTENT_PREVIEW": "true",
                "CHANGFENG_INTENT_MODEL_ENABLED": "true", "CHANGFENG_REPLY_MODEL_ENABLED": "true",
                "CHANGFENG_ACADEMIC_BASE_URL": "http://127.0.0.1:18110",
                "CHANGFENG_CAREER_BASE_URL": "http://127.0.0.1:18111",
                "CHANGFENG_ACADEMIC_COUNSELOR_MAP": json.dumps(COUNSELORS),
                "CHANGFENG_CAREER_COUNSELOR_MAP": json.dumps(COUNSELORS),
                "CHANGFENG_ACADEMIC_HARNESS_TOKEN": academic, "CHANGFENG_CAREER_HARNESS_TOKEN": career,
            }, 18100)
            yield
        finally:
            for proc in reversed(processes):
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=6)
                    except TimeoutExpired:
                        proc.kill()
                        proc.wait()


async def turn_request(client, headers, session, question, case, expected, wave, account, db):
    body = dict(client_message_id=uuid.uuid4().hex, message=question)
    rid = done = first = event = None
    allowed = False
    pieces = []
    start = time.monotonic()
    async with client.stream("POST", f"sessions/{session}/messages", json=body, headers=headers) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                event = line[6:].strip()
            if not line.startswith("data:"):
                continue
            data = json.loads(line[5:])
            if event == "accepted":
                rid = data["request_id"]
                assert data["session_id"] == session and not data["replayed"]
            elif event == "step" and data["step"] == "output_decision":
                allowed = data["state"] == "allowed"
            elif event == "delta":
                assert allowed, "输出审核放行前出现正文"
                if first is None:
                    first = (time.monotonic() - start) * 1000
                pieces.append(data["text"])
            elif event == "done":
                elapsed = (time.monotonic() - start) * 1000
                done = data
    assert done and rid and done["session_id"] == session and done["request_id"] == rid
    reply = done.get("reply") or {}
    text = reply.get("text", "")
    with sqlite3.connect(db.as_uri()+"?mode=ro", uri=True) as con:
        record = json.loads(con.execute("SELECT result_json FROM chat_turn WHERE request_id=?", (rid,)).fetchone()[0])
    assert "".join(pieces) == text == (record.get("reply") or {}).get("text", "")
    refs = set(record.get("protected_subject_refs", []))
    required = {k+":"+expected["id"] for k in {"A": ["xh"], "C": ["pc"], "M": ["xh", "pc"]}[case[0]]}
    assert refs <= required, "回复出现其他学生的资料"
    ok = done["status"] in ("answered", "partial") and allowed and refs == required
    if "average" in expected:
        ok &= f"样例课程平均分 {expected['average']:g}" in text and f"绩点 {expected['gpa']:g}" in text
    if "jobs" in expected:
        cites = reply.get("citations", [])
        ok &= ("鹏程就业推荐" in text and f"岗位 {expected['jobs']} 个" in text and bool(cites)
               and all(c["source_ref"].startswith("career:"+rid+":") for c in cites))
    return dict(wave=wave, case=case, id=rid, account=account, status=done["status"],
                ok=ok, done=elapsed, first=first, start=start)


async def run(output):
    if not __debug__:
        raise RuntimeError("核验需要启用 Python 断言")
    _, rows = read_rows(HISTORY)
    plan = {r["题号"]: r["模拟问句"] for r in rows}
    expected = json.loads(Path(__file__).with_name("parallel_expected.json").read_text())
    tokens = {k: secrets.token_hex(24) for k in COUNSELORS}
    auth = [{"Authorization": "Bearer "+t} for t in tokens.values()]
    output.mkdir(mode=0o700)
    (output/"plan.json").write_text(json.dumps([dict(caseId=k, message=v) for k, v in plan.items()], ensure_ascii=False))
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp).resolve() / "live.sqlite3"
        with services(output, db, tokens), (output/"parallel.jsonl").open("x") as file:
            async with httpx.AsyncClient(base_url="http://127.0.0.1:18100/v1/chat/", timeout=55, trust_env=False) as client:
                async def new(headers):
                    response = await client.post("sessions", headers=headers)
                    response.raise_for_status()
                    return response.json()["session_id"]

                for wave, cases in enumerate(WAVES, 1):
                    sessions = await asyncio.gather(*(new(h) for h in auth))
                    assert len(set(sessions)) == 3
                    group = await asyncio.gather(*(
                        turn_request(client, auth[i], sessions[i], plan[k], k, expected[k], wave, i, db)
                        for i, k in enumerate(cases)
                    ))
                    other = await client.get(f"sessions/{sessions[0]}/messages", headers=auth[1])
                    assert other.status_code == 404, "跨账号历史访问异常"
                    for result in group:
                        file.write(json.dumps(result)+"\n")
                    file.flush()
                    print(wave, [(r["case"], round(r["done"]), r["ok"]) for r in group], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="新建的结果目录")
    asyncio.run(run(parser.parse_args().output.resolve()))
