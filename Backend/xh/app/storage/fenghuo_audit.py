"""Append-only development audit. Commit critical events with the business write."""

import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from uuid import uuid4

from app.domain.fenghuo_policy import DEMO_VERSION, VERSION
from app.errors import AppError


@dataclass
class Event:
    directory: Path
    action: str
    actor: str = "anonymous"
    role: str = "anonymous"
    can_review: bool = field(default=False, kw_only=True)
    target: str | None = None
    version: str | None = None
    request_id: str = field(default_factory=lambda: uuid4().hex)
    started: float = field(default_factory=monotonic)
    committed: bool = False
    outcome: str = "created"

    @property
    def path(self) -> Path:
        return self.directory / "audit" / "fenghuo.sqlite3"

    def _attach(self, db: sqlite3.Connection):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch(mode=0o600)
        db.execute("ATTACH DATABASE ? AS audit", (str(self.path),))
        db.execute("""CREATE TABLE IF NOT EXISTS audit.events (
            id INTEGER PRIMARY KEY, occurred_at TEXT NOT NULL, request_id TEXT UNIQUE NOT NULL,
            actor TEXT NOT NULL, role TEXT NOT NULL, action TEXT NOT NULL,
            target TEXT, version TEXT, policy_version TEXT, outcome TEXT NOT NULL, elapsed_ms INTEGER NOT NULL
        )""")
        for op in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS audit.no_{op}
                BEFORE {op} ON events BEGIN SELECT RAISE(ABORT, 'append only'); END""")

    def _append(self, db: sqlite3.Connection, outcome: str):
        # Only generated draft/record identifiers and known version formats, never arbitrary URL input.
        target = self.target if re.fullmatch(r"[a-f0-9]{32}", self.target or "") else None
        version = self.version if self.version == DEMO_VERSION or re.fullmatch(
            r"document-[a-f0-9]{32}", self.version or "") else None
        db.execute("""INSERT INTO audit.events
            (occurred_at,request_id,actor,role,action,target,version,policy_version,outcome,elapsed_ms)
            VALUES (?,?,?,?,?,?,?,?,?,?)""", (
            datetime.now(timezone.utc).isoformat(), self.request_id, self.actor, self.role, self.action,
            target, version, VERSION if version == DEMO_VERSION else None, outcome,
            round((monotonic() - self.started) * 1000),
        ))

    def record(self, outcome: str):
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
            self._attach(db)
            self._append(db, outcome)
        self.committed = True

    def history(self, before: int | None, limit: int, target: str | None) -> dict:
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
            self._attach(db)
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT * FROM audit.events
                WHERE (? IS NULL OR id < ?) AND (? IS NULL OR target = ?)
                ORDER BY id DESC LIMIT ?""", (before, before, target, target, limit + 1)).fetchall()
        return {"events": [dict(r) for r in rows[:limit]], "next_before": rows[limit-1]["id"] if len(rows) > limit else None}


@contextmanager
def audited_write(db: sqlite3.Connection, event: Event):
    """Both files use SQLite rollback journals. No successful mutation without a matching event."""
    try:
        event._attach(db)
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield
            event._append(db, event.outcome)
        event.committed = True
    except (sqlite3.Error, OSError) as exc:
        raise AppError(503, "FENGHUO_WRITE_UNAVAILABLE", "操作或审计暂不可用") from exc
