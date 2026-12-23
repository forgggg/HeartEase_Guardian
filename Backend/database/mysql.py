"""Read-only access to a MySQL datasource. Do not pass the file or credentials to chat."""
import configparser
import ssl
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import pymysql

CONFIG = Path(__file__).resolve().parents[2] / "config/database.local.ini"
CHAT_COLUMNS = {
    "chat_session": {"id", "owner_id", "version", "state_json", "updated_at"},
    "chat_turn": {"request_id", "session_id", "client_message_id", "turn_no", "version", "fingerprint",
                  "deadline", "result_json", "published_at", "pending_session"},
    "chat_subject": {"request_id", "student_id"},
    "chat_evidence": {"request_id", "task_id", "seq", "source_type", "source_ref", "evidence_id", "locator"},
    "chat_memory_source": {"source_id", "recap_id", "session_id"},
    "chat_memory_summary": {"source_id", "session_id", "segment", "turn_no"},
    "chat_task": {"request_id", "session_id", "task_id", "agent", "intent", "status", "duration_ms",
                  "task_key", "digest", "resume"},
    "chat_task_subject": {"request_id", "task_id", "subject_ref", "mention"},
}


class ConfigurationError(ValueError):
    """Safe messages, even if the file is malformed."""


@dataclass(frozen=True, repr=False)
class DataSource:
    host: str
    port: int
    database: str
    username: str
    password: str = field(repr=False)
    ca: Path | None = None


def load_datasource(path: Path = CONFIG) -> DataSource:
    # No interpolation or inline comments. Passwords can contain %, #, ;, @ and =.
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    try:
        with path.open(encoding="utf-8-sig") as stream:
            parser.read_file(stream)
        section = parser["datasource"]
        url = section["url"]
        address = urlsplit(url.removeprefix("jdbc:"))
        port = address.port
        user, password = section["username"], section["password"]
    except (KeyError, OSError, ValueError, configparser.Error):
        raise ConfigurationError("请检查本机数据库配置文件和必填项。") from None
    if section.get("driver-class-name") != "com.mysql.cj.jdbc.Driver":
        raise ConfigurationError("需要 MySQL JDBC 驱动配置。")
    database = address.path.removeprefix("/")
    if (not url.startswith("jdbc:mysql://") or not address.hostname or address.username is not None
            or address.query or address.fragment or port == 0 or not database or "/" in database):
        raise ConfigurationError("请填写 jdbc:mysql://主机:端口/库名，连接参数和凭据须分开配置。")
    if not user or not password:
        raise ConfigurationError("请在指定的本机配置文件填写 username 和 password。")
    ca = section.get("ssl-ca")
    return DataSource(address.hostname, port or 3306, database, user, password, path.parent / ca if ca else None)


@contextmanager
def read_only(source: DataSource, *, plaintext_yiban_test: bool = False):
    # Old installations may still satisfy the project's former >=1.1 pin.
    # Require the driver with mandatory TLS for an explicit SSL context before login.
    if pymysql.VERSION[:3] < (1, 2, 4):
        raise ConfigurationError("请按根目录 requirements.txt 升级 PyMySQL 后再检查连接。")
    if plaintext_yiban_test and source.database != "yiban":
        raise ConfigurationError("明文联调仅允许指定的 yiban 测试来源。")
    # Explicit opt-in only. Never retry a failed TLS handshake without TLS.
    secure = ({"ssl_disabled": True} if plaintext_yiban_test else
              {"ssl": ssl.create_default_context(cafile=source.ca)})
    connection = pymysql.connect(
        host=source.host, port=source.port, user=source.username, password=source.password,
        database=source.database, charset="utf8mb4", local_infile=False, **secure,
        connect_timeout=5, read_timeout=10, write_timeout=5, autocommit=False,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute("START TRANSACTION READ ONLY")
            yield cursor
    finally:
        try:
            connection.rollback()
        finally:
            connection.close()


def check(source: DataSource, *, schema: bool = False) -> list[str]:
    """Read connection state and optionally column metadata only."""
    with read_only(source) as cursor:
        cursor.execute("SELECT 1")
        if cursor.fetchone() != (1,):
            raise RuntimeError("数据库探测失败")
        if not schema:
            return []
        cursor.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema=DATABASE() AND table_name IN %s", (tuple(CHAT_COLUMNS),),
        )
        found = set(cursor.fetchall())
        return sorted(f"{table}.{col}" for table, cols in CHAT_COLUMNS.items()
                      for col in cols if (table, col) not in found)
