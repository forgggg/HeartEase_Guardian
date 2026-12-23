"""Explicit target connection. No source connection or DDL is ever used here."""

import configparser
import json
import ssl
from contextlib import contextmanager
from pathlib import Path

import pymysql

from .mysql import CHAT_COLUMNS, ConfigurationError, DataSource, load_datasource

ROOT = Path(__file__).resolve().parents[2]
APP_CONFIG = ROOT / "config/changfeng.local.ini"
CORE = json.loads((ROOT / "docs/database/core_fields.json").read_text(encoding="utf-8"))


class DatabaseUnavailable(RuntimeError):
    """Sanitized failure for callers and logs."""


class Application:
    def __init__(self, source: DataSource, *, synthetic: bool, socket: str | None = None):
        self.synthetic = synthetic
        if source.database != ("changfeng_test" if synthetic else "changfeng"):
            raise ConfigurationError("目标必须是独立的长风应用库，且与所选环境一致。")
        if socket and (not synthetic or source.host != "localhost" or not Path(socket).is_absolute()):
            raise ConfigurationError("本机套接字仅用于隔离测试库。")
        self._source = source
        self._socket = socket

    @classmethod
    def load(cls, path: Path, *, synthetic: bool):
        source = load_datasource(path)
        parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
        parser.read(path, encoding="utf-8-sig")
        return cls(source, synthetic=synthetic, socket=parser["datasource"].get("unix-socket") or None)

    @contextmanager
    def transaction(self, *, write=False):
        s = self._source
        if pymysql.VERSION[:3] < (1, 2, 4):
            raise ConfigurationError("请按 requirements.txt 升级 PyMySQL。")
        try:
            secure = (
                {"unix_socket": self._socket, "ssl_disabled": True}
                if self._socket
                else {"ssl": ssl.create_default_context(cafile=s.ca)}
            )
            db = pymysql.connect(
                host=s.host,
                port=s.port,
                user=s.username,
                password=s.password,
                database=s.database,
                local_infile=False,
                charset="utf8mb4",
                connect_timeout=4,
                read_timeout=15,
                write_timeout=15,
                cursorclass=pymysql.cursors.DictCursor,
                **secure,
            )
            try:
                with db.cursor() as cur:
                    cur.execute("SET time_zone='+08:00'")
                    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    cur.execute("START TRANSACTION" if write else "START TRANSACTION READ ONLY")
                    # A locking read prevents the marker check from opening a stale consistent
                    # snapshot before a writer acquires the session / publication lock.
                    cur.execute(
                        "SELECT DATABASE() AS db_name,version,dataset FROM changfeng_schema"
                        + (" FOR SHARE" if write else "")
                    )
                    if cur.fetchall() != [
                        {
                            "db_name": s.database,
                            "version": 8,
                            "dataset": "synthetic" if self.synthetic else "managed",
                        }
                    ]:
                        raise ConfigurationError("长风应用库版本或环境标识不正确。")
                    yield cur
                if write:
                    db.commit()
                else:
                    db.rollback()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()
        except (pymysql.MySQLError, OSError):
            # Do not expose endpoint, account, SQL or input values in an exception.
            raise DatabaseUnavailable("长风应用库不可用") from None

    def check_schema(self):
        with self.transaction() as cur:
            cur.execute(
                "SELECT table_name AS t,column_name AS c FROM information_schema.columns "
                "WHERE table_schema=DATABASE()"
            )
            found = {(r["t"], r["c"]) for r in cur.fetchall()}
        required = (
            CORE
            | CHAT_COLUMNS
            | {
                "chat_task_subject": CHAT_COLUMNS["chat_task_subject"] | {"session_id"},
                "cf_memory_subject": {"source_id", "local_id", "mention"},
                "cf_memory_task": {"source_id", "local_id", "rowid", "digest"},
                "app_actor": {
                    "revision",
                    "organization",
                    "actor_id",
                    "enabled",
                    "display_name",
                    "actor_kind",
                },
                "actor_role": {"actor_id", "role_id"},
                "access_policy": {"role_id", "resource_code", "operation"},
                "data_access_audit": {
                    "request_id",
                    "actor_id",
                    "service_code",
                    "operation",
                    "resource_code",
                    "decision",
                    "reason_code",
                    "data_version",
                    "target_ref",
                },
                "student_access_scope": {
                    "actor_id",
                    "student_id",
                    "valid_from",
                    "valid_until",
                    "revoked_at",
                    "directory_batch",
                    "grant_revision",
                    "resource_code",
                    "grant_ref",
                },
                "school_import_batch": {
                    "batch_id",
                    "expires_at",
                    "digest",
                    "source_cutoff",
                    "source_code",
                    "accepted_count",
                    "input_count",
                    "rejected_count",
                },
                "source_identity_mapping": {
                    "student_id",
                    "student_number",
                    "source_id",
                    "person_id",
                    "source_code",
                },
                "data_publish_version": {"domain", "batch_id"},
                "counselor_assignment_candidate": {
                    "match_kind",
                    "batch_id",
                    "student_id",
                    "effective_from",
                    "teacher_person_id",
                },
                "data_quality_issue": {"batch_id", "reason", "source_id"},
                "fenghuo_receipt": {"owner", "fingerprint", "event_id", "seen"},
            }
        )
        missing = sorted(f"{t}.{c}" for t, cols in required.items() for c in cols if (t, c) not in found)
        if ("chat_task", "task_order") not in found:
            missing.append("chat_task.task_order")
        if missing:
            raise ConfigurationError("长风应用库缺少字段 " + ", ".join(missing))
