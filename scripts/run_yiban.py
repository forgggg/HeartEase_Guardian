"""Provision once or serve the loopback-only, read-only yiban test directory."""
import argparse
import hashlib
import os
from pathlib import Path
import secrets
import sys
import time
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from Backend.common.config import Settings
from Backend.database.mysql import load_datasource
from Backend.database.yiban import Binding, FIELDS, YibanDirectory, endpoint, select_group


def private_create(path: Path, value: str):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(value + "\n")


def provision(source, grant_file, *, limit, plaintext):
    token_file = grant_file.with_suffix(".txt")
    if grant_file.exists() or token_file.exists():
        raise FileExistsError
    teacher, ref, rows = select_group(source, limit=limit, plaintext=plaintext)
    token = secrets.token_urlsafe(32)
    grant = Binding(mode="yiban_test", actor="yiban_" + secrets.token_hex(8),
                    token_digest=hashlib.sha256(token.encode()).hexdigest(), grant_nonce=secrets.token_hex(32),
                    source=endpoint(source),
                    teacher_id=teacher, teacher_ref=ref, rows=rows, fields=sorted(FIELDS),
                    enabled=True, expires=int(time.time()) + 7 * 86400)
    private_create(token_file, token)
    try:
        private_create(grant_file, grant.model_dump_json(indent=2))
    except Exception:
        token_file.unlink()
        raise
    print(f"已创建独立联调身份，共 {len(rows)} 名学生，到期时间 {datetime.fromtimestamp(grant.expires)}。")
    print("联调口令仅保存在本机", token_file)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provision", action="store_true", help="仅首次授权时创建一个独立身份，不启动服务")
    parser.add_argument("--max-students", type=int, default=20, choices=range(1, 21))
    parser.add_argument("--allow-plaintext-test", action="store_true", help="仅限获准的本机测试，远端链路未加密")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    os.umask(0o077)
    os.chdir(ROOT)
    os.environ.update({
        "CHANGFENG_ENV": "dev", "CHANGFENG_AUTH_MODE": "yiban_test", "CHANGFENG_DATA_SOURCE": "yiban",
        "CHANGFENG_YIBAN_TEST_ALLOW_PLAINTEXT": str(args.allow_plaintext_test),
        "CHANGFENG_INTENT_PREVIEW": "true", "CHANGFENG_DEMO_REPLY": "false",
        "CHANGFENG_REVIEW_PROVIDER": "ollama", "CHANGFENG_INTENT_ROUTING_VERSION": "v2",
        "CHANGFENG_INTENT_MODEL_ENABLED": "true", "CHANGFENG_REPLY_MODEL_ENABLED": "true",
        "CHANGFENG_REVIEW_TIMEOUT_SECONDS": "20", "CHANGFENG_TURN_TIMEOUT_SECONDS": "110",
        "CHANGFENG_INTENT_MODEL_TIMEOUT_SECONDS": "40", "CHANGFENG_REPLY_MODEL_TIMEOUT_SECONDS": "40",
        "CHANGFENG_ACADEMIC_TIMEOUT_SECONDS": "10", "CHANGFENG_CAREER_TIMEOUT_SECONDS": "10",
    })
    if args.allow_plaintext_test:
        print("注意：已显式启用本机 yiban 非 TLS 测试，数据库传输未加密。", flush=True)
    try:
        settings = Settings()
        source = load_datasource(settings.yiban_source_config)
        if args.provision:
            provision(source, settings.yiban_access_file, limit=args.max_students, plaintext=args.allow_plaintext_test)
            return
        directory = YibanDirectory(source, settings.yiban_access_file, plaintext=args.allow_plaintext_test)
        directory.check()
    except FileExistsError:
        sys.exit("本机已有联调授权或口令，拒绝覆盖。")
    except Exception as error:
        sys.exit(f"本机配置、授权或只读探测失败（{type(error).__name__}），已停止。")
    import uvicorn
    uvicorn.run("Backend.common.main:app", host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
