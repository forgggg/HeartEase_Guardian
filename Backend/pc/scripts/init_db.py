"""初始化鹏程数据库。仅在 MySQL 招聘模式下附加旧版招聘表。

用法：.venv/bin/python scripts/init_db.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

PC_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PC_DIR))

from app.config import settings  # noqa: E402

SQL_DIR = PC_DIR / "sql"


def split_statements(sql: str) -> list[str]:
    lines = [line for line in sql.splitlines() if not line.strip().startswith("--")]
    statements = []
    for chunk in "\n".join(lines).split(";"):
        statement = chunk.strip()
        if statement:
            statements.append(statement)
    return statements


def schema_files(recruitment_backend: str) -> list[Path]:
    files = sorted(SQL_DIR.glob("*.sql"))
    if recruitment_backend == "mysql":
        files.append(SQL_DIR / "optional" / "002_recruitment.sql")
    return files


def main() -> None:
    config = settings()
    url = make_url(config.database_url)
    database = url.database
    if not database:
        raise SystemExit("DATABASE_URL 缺少数据库名")

    # URL.set 会忽略 None。建库时先连接服务器，避免要求目标库已经存在。
    server = create_engine(url.set(database=""), connect_args={"connect_timeout": 5})
    with server.begin() as conn:
        conn.execute(
            text(
                f"CREATE DATABASE IF NOT EXISTS `{database}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
            )
        )

    engine = create_engine(
        url,
        connect_args={
            "connect_timeout": 5,
            "init_command": "SET time_zone = '+08:00'",
        },
    )
    applied = 0
    for file in schema_files(config.recruitment_backend):
        for statement in split_statements(re.sub(r"/\*.*?\*/", "", file.read_text(encoding="utf-8"), flags=re.S)):
            with engine.begin() as conn:
                conn.execute(text(statement))
            applied += 1
        print(f"applied {file.name}")

    with engine.connect() as conn:
        tables = [
            row[0]
            for row in conn.execute(text("SHOW TABLES"))
        ]
    print(f"database={database} statements={applied} tables={len(tables)}")
    for name in tables:
        print(" -", name)


if __name__ == "__main__":
    main()
