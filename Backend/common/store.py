import hashlib
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from ..intent.models import IntentTask, SessionQuery
from . import memory_index
from .models import PublishedTurn, SendMessage, SessionState
from .session_memory import AnalysisScope, SegmentEntry


class SessionNotFound(Exception):
    pass


class MessageConflict(Exception):
    pass


class SessionBusy(Exception):
    pass


@dataclass(frozen=True)
class Turn:
    session_id: str
    client_message_id: str
    request_id: str
    version: int
    result: PublishedTurn | None
    fingerprint: str | None = None

    def is_retry_of(self, message: SendMessage) -> bool:
        original = message.model_copy(update={"client_message_id": self.client_message_id})
        return self.fingerprint == hashlib.sha256(original.model_dump_json().encode()).hexdigest()


@dataclass(frozen=True)
class Snapshot:
    version: int
    state: SessionState
    history: list[Turn]


class ChatStore(Protocol):
    def initialize(self) -> None: ...
    def create_session(self, owner_id: str) -> str: ...
    def reserve(
        self, owner_id: str, session_id: str, message: SendMessage, timeout: float
    ) -> tuple[Turn, bool]: ...
    def get_turn(self, request_id: str) -> Turn: ...
    def finish(self, turn: Turn, result: PublishedTurn) -> None: ...
    def snapshot(self, owner_id: str, session_id: str, limit: int | None = None) -> Snapshot: ...
    def sources(self, owner_id: str, request_id: str, refs: list[str]) -> list[Turn]: ...
    def memory_entries(self, owner_id: str, turn: Turn, query: SessionQuery | AnalysisScope, limit: int) -> list[SegmentEntry]: ...
    def recover_task(self, owner_id: str, turn: Turn, source: str, key: str) -> IntentTask | None: ...
    def redact_revoked(self, owner_id: str, turn: Turn) -> None: ...


class SQLiteChatStore:
    def __init__(self, path: Path, retention_seconds: int | None = None):
        self.path = path
        self.retention_seconds = retention_seconds

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA secure_delete = ON")
            yield db

    def initialize(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            self.path.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            if self.path.is_symlink() or not self.path.is_file():
                raise ValueError("聊天库需使用普通文件")
            self.path.chmod(0o600)
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS chat_session (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    state_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS chat_turn (
                    position INTEGER PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES chat_session(id),
                    client_message_id TEXT NOT NULL,
                    request_id TEXT NOT NULL UNIQUE,
                    fingerprint TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    deadline REAL NOT NULL,
                    result_json TEXT,
                    UNIQUE (session_id, client_message_id)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS chat_turn_one_pending
                ON chat_turn (session_id) WHERE result_json IS NULL;
                CREATE INDEX IF NOT EXISTS chat_turn_history
                ON chat_turn (session_id, position);
                CREATE TABLE IF NOT EXISTS chat_memory_source (
                    source_id TEXT NOT NULL REFERENCES chat_turn(request_id),
                    recap_id TEXT NOT NULL REFERENCES chat_turn(request_id),
                    PRIMARY KEY (source_id, recap_id)
                );
            """)

            db.executescript(memory_index.SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            # Older turns have no reliable publication time. Never infer a deletion date.
            if "published_at" not in {r["name"] for r in db.execute("PRAGMA table_info(chat_turn)")}:
                db.execute("ALTER TABLE chat_turn ADD COLUMN published_at REAL")
            db.execute("CREATE INDEX IF NOT EXISTS chat_expiry ON chat_turn(published_at)")
            self._expire_content(db)

    @staticmethod
    def _redact(db: sqlite3.Connection, session_id: str, request_id: str) -> None:
        # Retain only the idempotency envelope. A replay can never re-run the original query.
        db.execute("""WITH RECURSIVE affected(id) AS (
                          SELECT ? UNION SELECT recap_id FROM chat_memory_source
                          JOIN affected ON source_id=affected.id
                      ) UPDATE chat_turn SET result_json=?, published_at=NULL
                      WHERE session_id=? AND result_json IS NOT NULL AND request_id IN (SELECT id FROM affected)""",
                   (request_id, PublishedTurn(status="denied").model_dump_json(exclude_defaults=True), session_id))
        db.execute("DELETE FROM chat_memory_summary WHERE session_id=? AND source_id=?", (session_id, request_id))
        db.execute("""DELETE FROM chat_memory_source WHERE recap_id IN
                      (SELECT request_id FROM chat_turn WHERE session_id=? AND published_at IS NULL)""",
                   (session_id,))
        # A more recent state can still carry a subject or pending tasks from this turn.
        db.execute("UPDATE chat_session SET state_json='{}' WHERE id=?", (session_id,))

    def redact_revoked(self, owner_id: str, turn: Turn) -> None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.session(db, owner_id, turn.session_id)
            self._redact(db, turn.session_id, turn.request_id)

    def _expire_content(self, db: sqlite3.Connection) -> None:
        if self.retention_seconds is None:
            return
        expired = db.execute("SELECT session_id, request_id FROM chat_turn WHERE published_at <= ?",
                             (time.time() - self.retention_seconds,)).fetchall()
        for row in expired:
            self._redact(db, row["session_id"], row["request_id"])

    def purge_expired(self) -> None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_content(db)

    def create_session(self, owner_id: str) -> str:
        session_id = uuid4().hex
        with self.connection() as db:
            db.execute("INSERT INTO chat_session (id, owner_id) VALUES (?, ?)", (session_id, owner_id))
        return session_id

    @staticmethod
    def session(db: sqlite3.Connection, owner_id: str, session_id: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT version, state_json FROM chat_session WHERE id = ? AND owner_id = ?",
            (session_id, owner_id),
        ).fetchone()
        if row is None:
            raise SessionNotFound
        return row

    @staticmethod
    def turn(row: sqlite3.Row) -> Turn:
        return Turn(
            session_id=row["session_id"],
            client_message_id=row["client_message_id"],
            request_id=row["request_id"],
            version=row["version"],
            fingerprint=row["fingerprint"],
            result=PublishedTurn.model_validate_json(row["result_json"]) if row["result_json"] else None,
        )

    @staticmethod
    def expire_pending(db: sqlite3.Connection, session_id: str) -> None:
        db.execute(
            """UPDATE chat_turn SET result_json = ?
               WHERE session_id = ? AND result_json IS NULL AND deadline <= ?""",
            (PublishedTurn(status="unavailable").model_dump_json(), session_id, time.time()),
        )

    def reserve(
        self, owner_id: str, session_id: str, message: SendMessage, timeout: float
    ) -> tuple[Turn, bool]:
        fingerprint = hashlib.sha256(message.model_dump_json().encode()).hexdigest()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_content(db)
            session = self.session(db, owner_id, session_id)
            self.expire_pending(db, session_id)
            row = db.execute(
                "SELECT * FROM chat_turn WHERE session_id = ? AND client_message_id = ?",
                (session_id, message.client_message_id),
            ).fetchone()
            if row is not None:
                if row["fingerprint"] != fingerprint:
                    raise MessageConflict
                return self.turn(row), False
            if db.execute(
                "SELECT 1 FROM chat_turn WHERE session_id = ? AND result_json IS NULL", (session_id,)
            ).fetchone():
                raise SessionBusy

            request_id = uuid4().hex
            db.execute(
                """INSERT INTO chat_turn
                   (session_id, client_message_id, request_id, fingerprint, version, deadline)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (session_id, message.client_message_id, request_id, fingerprint,
                 session["version"], time.time() + timeout),
            )
            return Turn(session_id, message.client_message_id, request_id, session["version"], None), True

    def get_turn(self, request_id: str) -> Turn:
        with self.connection() as db:
            if self.retention_seconds:
                db.execute("BEGIN IMMEDIATE")
                self._expire_content(db)
            row = db.execute("SELECT * FROM chat_turn WHERE request_id = ?", (request_id,)).fetchone()
            if row["result_json"] is None and row["deadline"] <= time.time():
                self.expire_pending(db, row["session_id"])
                row = db.execute("SELECT * FROM chat_turn WHERE request_id = ?", (request_id,)).fetchone()
            return self.turn(row)

    @classmethod
    def _sources(cls, db: sqlite3.Connection, request_id: str, refs: list[str]) -> list[Turn]:
        slots = ",".join("?" for _ in refs)
        rows = db.execute(f"""SELECT s.* FROM chat_turn t JOIN chat_turn s ON s.session_id=t.session_id
                              WHERE t.request_id=? AND s.position<t.position AND s.result_json IS NOT NULL
                              AND s.request_id IN ({slots})""", (request_id, *refs))
        return [cls.turn(row) for row in rows]

    def sources(self, owner_id: str, request_id: str, refs: list[str]) -> list[Turn]:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE" if self.retention_seconds else "BEGIN")
            self._expire_content(db)
            row = db.execute("SELECT session_id FROM chat_turn WHERE request_id=?", (request_id,)).fetchone()
            if row is None:
                raise SessionNotFound
            self.session(db, owner_id, row["session_id"])
            return self._sources(db, request_id, refs)

    def memory_entries(self, owner_id: str, turn: Turn, query: SessionQuery | AnalysisScope, limit: int) -> list[SegmentEntry]:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE" if self.retention_seconds else "BEGIN")
            self._expire_content(db)
            if self.session(db, owner_id, turn.session_id)["version"] != turn.version:
                raise MessageConflict
            return memory_index.entries(db, turn.session_id, query, limit)

    def recover_task(self, owner_id: str, turn: Turn, source: str, key: str) -> IntentTask | None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE" if self.retention_seconds else "BEGIN")
            self._expire_content(db)
            if self.session(db, owner_id, turn.session_id)["version"] != turn.version:
                raise MessageConflict
            return memory_index.recovery(db, turn.session_id, source, key)

    def finish(self, turn: Turn, result: PublishedTurn) -> None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.expire_pending(db, turn.session_id)
            version = db.execute(
                "SELECT version FROM chat_session WHERE id = ?", (turn.session_id,)
            ).fetchone()["version"]
            if version != turn.version:
                result = PublishedTurn(status="unavailable")
            if result.memory_sources:
                # A source may have expired or been redacted while output review was running.
                self._expire_content(db)
                sources = self._sources(db, turn.request_id, result.memory_sources)
                if len(sources) != len(result.memory_sources) or any(not result.can_reference(s.result) for s in sources):
                    result = PublishedTurn(status="denied")
            saved = db.execute(
                "UPDATE chat_turn SET result_json = ?, published_at = ? WHERE request_id = ? AND result_json IS NULL",
                (result.model_dump_json(exclude={"session_update"}), time.time(), turn.request_id),
            )
            if saved.rowcount and version == turn.version:
                memory_index.append(db, turn.session_id, turn.request_id, result)
                if result.memory_sources:
                    db.executemany("INSERT INTO chat_memory_source VALUES (?, ?)",
                                   [(source, turn.request_id) for source in result.memory_sources])
                state = result.session_update
                db.execute(
                    """UPDATE chat_session SET version = version + 1,
                       state_json = COALESCE(?, state_json) WHERE id = ?""",
                    (state.model_dump_json() if state is not None else None, turn.session_id),
                )

    def snapshot(self, owner_id: str, session_id: str, limit: int | None = None) -> Snapshot:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE" if self.retention_seconds else "BEGIN")
            self._expire_content(db)
            session = self.session(db, owner_id, session_id)
            rows = db.execute(
                """SELECT * FROM chat_turn WHERE session_id = ? AND result_json IS NOT NULL
                   ORDER BY position DESC LIMIT ?""",
                (session_id, limit if limit is not None else -1),
            ).fetchall()
            return Snapshot(
                version=session["version"],
                state=SessionState.model_validate_json(session["state_json"]),
                history=[self.turn(row) for row in reversed(rows)],
            )
