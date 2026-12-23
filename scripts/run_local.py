"""Start, check or stop the three local Mock services under one supervisor."""

import argparse
import asyncio
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
PORTS = {"academic": 8010, "career": 8001, "common": 8000}
LABELS = {"academic": "学海", "career": "鹏程", "common": "公共后端"}
STATUS = {
    "ok": "正常",
    "unavailable": "无法连接或服务异常",
    "invalid_response": "响应格式异常",
    "unauthorized": "服务凭据或辅导员映射校验失败",
    "not_configured": "未配置",
}


def base_url(name):
    return f"http://{HOST}:{PORTS[name]}"


def local_settings():
    from Backend.common.config import Settings

    cfg = Settings()
    if cfg.data_source != "mock":
        raise RuntimeError("数据库模式请单独启动公共后端，不能混启模拟服务")
    if cfg.env != "dev" or cfg.auth_mode != "mock" or not cfg.intent_preview:
        raise RuntimeError("统一启动仅支持开发环境的 Mock 身份，请先启用意图联调。")
    if not (cfg.dev_tokens and cfg.academic_counselor_map and cfg.career_counselor_map):
        raise RuntimeError("请配置本地登录口令以及学海和鹏程的辅导员映射。")
    if not set(cfg.dev_tokens).intersection(
        cfg.academic_counselor_map, cfg.career_counselor_map
    ):
        raise RuntimeError("没有可同时访问学海和鹏程的本地联调账号。")
    return cfg


def environments():
    # Share each short-lived credential only with the backend and its corresponding service.
    common = {}
    xh = {
        "ACADEMIC_DATA_MODE": "auto",
        "ACADEMIC_EXCEL_DIR": str(ROOT / "data/academic"),
        "DATA_FILE": str(ROOT / "Backend/xh/app/data/mock/academic.json"),
        "MOCK_IDENTITY_FILE": str(ROOT / "data/mock/identity.json"),
        "AGENT_MODE": "template",
        "WENDIAN_MODE": "mock",
        "FENGHUO_MODE": "local",
        "FENGHUO_EXTRACTION_MODE": "mock",
    }
    pc = {
        "DATA_MODE": "mock",
        "IDENTITY_MODE": "mock",
        "STORE_BACKEND": "json",
        "DATA_DIR": str(ROOT / "data"),
        "MOCK_DIR": str(ROOT / "data/mock"),
        "RECRUITMENT_BACKEND": "mock",
        "RECRUITMENT_AS_OF": "2026-05-01",
        "RESUME_LLM_POLISH": "off",
        "LOG_FILE": "",
        "LOG_LEVEL": "WARNING",
    }
    for name, child in (("academic", xh), ("career", pc)):
        token = secrets.token_urlsafe(32)
        child["APP_ENV"] = "dev"
        child[name.upper() + "_HARNESS_TOKEN"] = token
        common[f"CHANGFENG_{name.upper()}_HARNESS_TOKEN"] = token
        common[f"CHANGFENG_{name.upper()}_BASE_URL"] = base_url(name)
    return {"academic": xh, "career": pc, "common": common}


def check_ports():
    for name, port in PORTS.items():
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((HOST, port))
            except OSError:
                raise RuntimeError(
                    f"{LABELS[name]}端口 {port} 无法绑定，请检查占用进程。未停止任何已有服务。"
                ) from None


def live(client, name):
    try:
        response = client.get(base_url(name) + "/health", timeout=2)
        body = response.json()
        return (
            response.status_code == 200
            and isinstance(body, dict)
            and body.get("status") == "ok"
            and (name != "common" or body.get("service") == "common")
        )
    except (httpx.HTTPError, ValueError):
        return False


def check_stack(client):
    states = {name: live(client, name) for name in PORTS}
    for name, up in states.items():
        print(f"{LABELS[name]} {PORTS[name]}  {'正常' if up else '不可用'}")
    if not states["common"]:
        return False
    try:
        response = client.get(base_url("common") + "/health/ready", timeout=17)
        checks = response.json()["checks"]
        for name in ("academic", "career"):
            print(f"公共后端 → {LABELS[name]}  {STATUS[checks[name]]}")
        return (
            all(states.values())
            and response.status_code == 200
            and checks == {"academic": "ok", "career": "ok"}
        )
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        print("依赖检查未完成，请核实公共后端版本及服务状态。")
        return False


async def check_models(cfg):
    """Explicit, CLI-only synthetic probes, through the same outbound policy as chat."""
    from Backend.common.main import (
        configure_ollama,
        configure_text_client,
        configure_volcengine,
    )
    from Backend.common.model_policy import review_projection
    from Backend.moderation.review import SemanticRequest

    async def probe(kind):
        if kind == "review":
            factory = {
                "ollama": configure_ollama,
                "volcengine": configure_volcengine,
            }.get(cfg.review_provider)
            if not factory:
                return None
            reviewer = factory(cfg)
            try:
                result = await review_projection(reviewer)(
                    SemanticRequest("input", {"message": "你好"}, {})
                )
                return result.verdict in {"allow", "uncertain"}
            finally:
                await reviewer.aclose()
        if not getattr(cfg, kind + "_model_enabled"):
            return None
        client = configure_text_client(cfg, kind)
        try:
            answer = await client.complete_json(
                [{"role": "user", "content": '请仅返回 JSON 对象 {"ok":true}'}],
                max_tokens=64,
            )
            return json.loads(answer) == {"ok": True}
        finally:
            await client.aclose()

    ok = True
    for kind, label in (("review", "审核"), ("intent", "意图"), ("reply", "回答")):
        if kind == "review" and cfg.review_provider == "rules-only":
            print("审核  rules-only，仅执行本地规则，无需审核模型。")
            continue
        try:
            result = await probe(kind)
        except (
            httpx.HTTPError,
            TimeoutError,
            ValueError,
            KeyError,
            TypeError,
            RuntimeError,
        ):
            result = False
        print(
            label
            + "模型  "
            + ("未启用" if result is None else "正常" if result else "调用失败")
        )
        ok &= result is not False
    return ok


def stop(children):
    for proc in reversed(list(children.values())):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def ensure_running(children):
    for name, proc in children.items():
        if proc.poll() is not None:
            raise RuntimeError(f"{LABELS[name]}已退出，请检查依赖和配置。")


def monitor(children, stopping=lambda: False):
    # The chat service can still explain outages and serve independent queries.
    # A lost data service after startup must not destroy the active login.
    reported = set()
    while children["common"].poll() is None:
        if stopping():
            return
        for name in ("academic", "career"):
            if name not in reported and children[name].poll() is not None:
                print(f"{LABELS[name]}已退出，公共后端仍在运行。请检查配置后重启本组服务。", file=sys.stderr)
                reported.add(name)
        time.sleep(1)
    raise RuntimeError("公共后端已退出，正在停止本次启动的业务服务。")


def run(client, stopping=lambda: False, ready_fd=None):
    cfg = local_settings()
    check_ports()
    print(f"开发环境审核模式  {cfg.review_provider}", flush=True)
    envs = environments()
    children = {}
    try:
        for name, folder in (("academic", "xh"), ("career", "pc"), ("common", None)):
            if stopping():
                return
            cwd = ROOT / "Backend" / folder if folder else ROOT
            app = "app.main:app" if folder else "Backend.common.main:app"
            env = dict(os.environ, **envs[name])
            env["PYTHONPATH"] = str(ROOT)
            children[name] = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    app,
                    "--host",
                    HOST,
                    "--port",
                    str(PORTS[name]),
                    "--no-access-log",
                    "--log-level",
                    "warning",
                ],
                cwd=cwd,
                env=env,
                start_new_session=True,
            )
            deadline = time.monotonic() + 60
            while not live(client, name):
                if stopping():
                    return
                ensure_running(children)
                if time.monotonic() > deadline:
                    raise RuntimeError(f"{LABELS[name]}启动超时。")
                time.sleep(0.2)
        ensure_running(children)
        if not check_stack(client):
            raise RuntimeError("启动检查未通过，正在停止本次启动的进程。")
        if stopping():
            return
        if ready_fd is not None:
            os.write(ready_fd, b"1")
            os.close(ready_fd)
        print(
            f"工作台已就绪  {base_url('common')}/  按 Ctrl+C 停止本组服务。", flush=True
        )
        monitor(children, stopping)
    finally:
        stop(children)


def main():
    parser = argparse.ArgumentParser(description="启动或检查本地模拟数据联调环境")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--background", action="store_true", help="后台启动，等待依赖检查完成")
    group.add_argument("--foreground", action="store_true", help="前台启动，按 Ctrl+C 停止")
    group.add_argument("--stop", action="store_true", help="停止本目录统一启动器管理的服务")
    group.add_argument(
        "--check", action="store_true", help="只检查运行中的三个服务及内部调用"
    )
    group.add_argument(
        "--check-models",
        action="store_true",
        help="只检查服务，并向已启用的模型发送合成探测请求",
    )
    args = parser.parse_args()
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)

    def shutdown(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, shutdown)
    try:
        from scripts.local_control import background, request_stop, supervisor

        if args.stop or args.background:
            if os.name != "posix":
                raise RuntimeError("请在此系统前台运行启动器，按 Ctrl+C 停止。")
            if args.stop:
                return request_stop()
            cfg = local_settings()
            check_ports()
            background(Path(__file__).resolve())
            print(f"工作台已就绪  {base_url('common')}/  审核模式 {cfg.review_provider}")
            print("使用 ./stop.sh 停止本组服务，日志见 .run/stack.log。")
            return 0
        with httpx.Client(trust_env=False) as client:
            if args.check or args.check_models:
                ok = check_stack(client)
                if args.check_models:
                    ok &= asyncio.run(check_models(local_settings()))
                return 0 if ok else 1
            ready = os.environ.pop("CF_READY_PIPE", None)
            with supervisor() as stopping:
                run(client, stopping, int(ready) if ready else None)
    except KeyboardInterrupt:
        return 0
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (ValueError, OSError, ImportError) as exc:
        print(
            f"请检查 Python 依赖与本地配置（{type(exc).__name__}）。", file=sys.stderr
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
