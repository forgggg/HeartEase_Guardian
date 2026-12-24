"""Run regression tests in a fresh, private MySQL instance with networking disabled."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = (
    "Backend/pc/sql/001_schema.sql",
    "Backend/pc/sql/optional/002_recruitment.sql",
    "docs/database/003_academic.sql",
    "docs/database/004_guardian.sql",
    "docs/database/006_session_memory.sql",
    "docs/database/008_application.sql",
)


def run(bindir: Path):
    # Never accept a socket, server address, account, database URL or data directory.
    with tempfile.TemporaryDirectory(prefix="cf-test-", dir="/tmp") as work:
        tmp = Path(work).resolve()
        socket = tmp / "test.sock"
        log = tmp / "mysql.log"
        base = [
            str(bindir / "mysqld"),
            "--no-defaults",
            f"--basedir={bindir.parent}",
            f"--datadir={tmp / 'data'}",
            f"--log-error={log}",
        ]
        cli = [
            str(bindir / "mysql"),
            "--no-defaults",
            "--protocol=socket",
            f"--socket={socket}",
            "-uroot",
            "--batch",
            "--skip-column-names",
        ]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MYSQL", "CHANGFENG_"))}
        env["MYSQL_TEST_LOGIN_FILE"] = str(tmp / "empty.cnf")
        subprocess.run([*base, "--initialize-insecure"], env=env, check=True)
        process = subprocess.Popen(
            [
                *base,
                f"--socket={socket}",
                f"--pid-file={tmp / 'mysqld.pid'}",
                "--skip-networking",
                "--mysqlx=OFF",
                "--skip-log-bin",
                "--secure-file-priv=NULL",
                "--innodb-buffer-pool-size=48M",
            ],
            env=env,
        )
        try:
            for _ in range(150):
                if process.poll() is not None:
                    raise RuntimeError("临时实例无法启动")
                if socket.is_socket():
                    probe = subprocess.run(
                        [*cli, "-e", "SELECT @@datadir,@@skip_networking"],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    if probe.returncode == 0:
                        if probe.stdout.strip().split() != [str(tmp / "data") + "/", "1"]:
                            raise RuntimeError("临时实例隔离校验失败")
                        break
                time.sleep(0.2)
            else:
                raise RuntimeError("临时实例启动超时")
            subprocess.run([*cli, "-e", "CREATE DATABASE changfeng_test"], env=env, check=True)
            for path in SCHEMA:
                with (ROOT / path).open("rb") as script:
                    subprocess.run([*cli, "changfeng_test"], stdin=script, env=env, check=True)
            env["CF_DISPOSABLE_MYSQL_SOCKET"] = str(socket)
            return subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "Backend/database/tests/test_application.py"],
                cwd=ROOT,
                env=env,
            ).returncode
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="在临时隔离实例运行长风 MySQL 回归，不接入现有数据库")
    parser.add_argument("--bin-dir", type=Path, help="mysql 与 mysqld 所在目录")
    args = parser.parse_args()
    fallback = shutil.which("mysqld")
    if os.name != "posix" or (not args.bin_dir and not fallback):
        parser.error("需要支持 Unix socket 的本地 MySQL，可通过 --bin-dir 指定安装目录")
    sys.exit(run(args.bin_dir.resolve() if args.bin_dir else Path(fallback).resolve().parent))
