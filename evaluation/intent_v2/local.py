"""Run the two real service adapters against the repository's fictional data."""

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

from Backend.common.config import Settings

from .batch import config

ROOT = Path(__file__).resolve().parents[2]
ACTOR = "preview_teacher"


@contextmanager
def services(*, rules_only=False):
    if rules_only:
        cfg = Settings(review_provider="rules-only")
        if not cfg.intent_preview or not cfg.intent_model_enabled or cfg.intent_model_first:
            raise ValueError("规则审核专项需启用 Mock 工作台与 V2 意图模型兜底")
    else:
        cfg = config()
    if Path.cwd() != ROOT or not all(
        (ROOT / "data/academic" / (name + ".xlsx")).is_file()
        for name in (
            "students",
            "academic_summary",
            "course_results",
            "attendance",
            "credit_progress",
            "remedial_records",
        )
    ):
        raise RuntimeError("请在包含学海模拟数据的仓库根目录运行")
    with tempfile.TemporaryDirectory(prefix="intent-v2-") as tmp:
        folder = Path(tmp)
        overrides = {}
        children = []
        try:
            for name, domain, setup in (
                (
                    "xh",
                    "academic",
                    {
                        "ACADEMIC_DATA_MODE": "auto",
                        "ACADEMIC_EXCEL_DIR": str(ROOT / "data/academic"),
                        "AGENT_MODE": "template",
                        "WENDIAN_MODE": "mock",
                        "FENGHUO_MODE": "local",
                        "FENGHUO_EXTRACTION_MODE": "mock",
                    },
                ),
                (
                    "pc",
                    "career",
                    {
                        "DATA_MODE": "mock",
                        "IDENTITY_MODE": "mock",
                        "STORE_BACKEND": "json",
                        "DATA_DIR": str(ROOT / "data"),
                        "RECRUITMENT_BACKEND": "mock",
                        "RECRUITMENT_AS_OF": "2026-05-01",
                    },
                ),
            ):
                key = secrets.token_hex(24)
                setup[domain.upper() + "_HARNESS_TOKEN"] = key
                env = dict(
                    os.environ,
                    **setup,
                    PYTHONPATH=str(ROOT),
                    APP_ENV="dev",
                    VAR_DIR=str(folder / name),
                    LOG_FILE="",
                )
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                url = f"http://127.0.0.1:{port}"
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "uvicorn",
                        "app.main:app",
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--no-access-log",
                    ],
                    cwd=ROOT / "Backend" / name,
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                children.append(proc)
                with httpx.Client(trust_env=False, timeout=2) as ping:
                    for _ in range(240):
                        if proc.poll() is not None:
                            raise RuntimeError(name + " 启动失败")
                        try:
                            if ping.get(url + "/openapi.json").is_success:
                                break
                        except httpx.TransportError:
                            pass
                        time.sleep(0.12)
                    else:
                        raise RuntimeError(name + " 未就绪")
                overrides[domain + "_base_url"] = url
                overrides[domain + "_harness_token"] = key

            def isolated(version):
                identity = folder / (version + ".json")
                identity.write_bytes((ROOT / "Backend/common/mock_identity.json").read_bytes())
                return Settings(
                    **(
                        cfg.model_dump()
                        | overrides
                        | {
                            "db_path": folder / (version + ".sqlite3"),
                            "mock_identity_file": identity,
                            "intent_routing_version": version,
                        }
                    )
                )

            yield isolated
        finally:
            for proc in children:
                if proc.poll() is None:
                    proc.terminate()
            for proc in children:
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def user_data(cfg):
    return json.loads(cfg.mock_identity_file.read_text())["users"][ACTOR]


def login(c, cfg):
    auth = c.post(
        "/v1/auth/login", headers={"authorization": "Bearer " + cfg.dev_tokens[ACTOR].get_secret_value()}
    )
    auth.raise_for_status()
    c.headers["authorization"] = "Bearer " + auth.json()["access_token"]


def session(c):
    response = c.post("/v1/chat/sessions")
    response.raise_for_status()
    return "/v1/chat/sessions/" + response.json()["session_id"] + "/messages"


def frames(response):
    response.raise_for_status()
    events = [
        (e.split("\n")[0][7:], json.loads(e.split("\n", 1)[1][6:]))
        for e in response.text.strip().split("\n\n")
        if e.startswith("event: ")
    ]
    if events[0][0] != "accepted" or events[-1][0] != "done":
        raise ValueError("事件流不完整")
    return events
