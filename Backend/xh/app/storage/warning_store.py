import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from app.domain.fenghuo import term_alias
from app.errors import AppError
from app.schemas.fenghuo import ReviewInput, WarningReviewRequest
from app.storage.fenghuo_audit import Event, audited_write
from app.schemas.responses import WarningResult


class WarningRecord(BaseModel):
    request_id: str
    student_id: str | None
    term: str | None
    created_at: datetime
    warning: WarningResult
    review: WarningReviewRequest | None = None
    reviewed_at: datetime | None = None


class WarningStore:
    def __init__(self, var_dir: Path) -> None:
        self.path = var_dir / "fenghuo.sqlite3"

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch(mode=0o600)
        connection = sqlite3.connect(self.path, isolation_level=None)
        try:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS warnings (
                    record_id TEXT PRIMARY KEY,
                    snapshot TEXT NOT NULL,
                    review TEXT,
                    reviewed_at TEXT
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS analysis_warnings (
                    request_id TEXT PRIMARY KEY,
                    record_id TEXT NOT NULL REFERENCES warnings(record_id)
                )"""
            )
        except Exception:
            connection.close()
            raise
        return connection

    def save(self, record: WarningRecord, *, is_analysis: bool = False) -> WarningRecord:
        event = Event(self.path.parent, "save_warning", "academic", "service",
                      target=record.warning.record_id, version=record.warning.ruleset_version)
        with closing(self._connect()) as connection, audited_write(connection, event):
            if is_analysis:
                row = connection.execute(
                    """SELECT warnings.snapshot FROM analysis_warnings
                       JOIN warnings USING (record_id) WHERE analysis_warnings.request_id = ?""",
                    (record.request_id,),
                ).fetchone()
                if row is not None:
                    previous = WarningRecord.model_validate_json(row[0])
                    if (previous.student_id, previous.term) != (record.student_id, record.term):
                        raise AppError(409, "REQUEST_ID_CONFLICT", "request_id已被其他分析任务使用")
                    event.target, event.version = previous.warning.record_id, previous.warning.ruleset_version
                    event.outcome = "replayed"
                    return previous
            connection.execute(
                "INSERT INTO warnings (record_id, snapshot) VALUES (?, ?)",
                (record.warning.record_id, record.model_dump_json()),
            )
            if is_analysis:
                connection.execute(
                    "INSERT INTO analysis_warnings (request_id, record_id) VALUES (?, ?)",
                    (record.request_id, record.warning.record_id),
                )
        return record

    def get(self, record_id: str) -> WarningRecord:
        if not self.path.exists():
            raise AppError(404, "WARNING_NOT_FOUND", "未找到可见记录")
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            row = connection.execute(
                "SELECT snapshot, review, reviewed_at FROM warnings WHERE record_id = ?",
                (record_id,),
            ).fetchone()
        if row is None:
            raise AppError(404, "WARNING_NOT_FOUND", "未找到可见记录")
        return self._decode(row)

    @staticmethod
    def _decode(row: tuple) -> WarningRecord:
        record = WarningRecord.model_validate_json(row[0])
        if row[1] is not None:
            record.review = WarningReviewRequest.model_validate_json(row[1])
            record.reviewed_at = datetime.fromisoformat(row[2])
        return record

    def triggered(self, student_id: str, term: str, limit: int) -> list[WarningRecord]:
        """Read persisted hits only. An empty development store needs no initialization."""
        if not self.path.exists():
            return []
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            rows = connection.execute(
                """SELECT snapshot, review, reviewed_at FROM warnings
                   WHERE json_extract(snapshot, '$.student_id') = ?
                     AND json_extract(snapshot, '$.term') IN (?, ?)
                     AND json_extract(snapshot, '$.warning.status') = 'hit'
                   ORDER BY json_extract(snapshot, '$.created_at') DESC, record_id DESC LIMIT ?""",
                (student_id, term, term_alias(term), limit),
            ).fetchall()
        return [self._decode(row) for row in rows]

    def queue(self, allowed: Callable[[str], bool], state: str, limit: int, before: str | None) -> dict:
        """Filter before pagination. No total counts, transcripts or reviewer notes."""
        items = []
        if not self.path.exists():
            if before:
                raise AppError(404, "WARNING_NOT_FOUND", "未找到可见记录")
            return {"items": [], "next_before": None}
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            boundary = None
            if before:
                row = db.execute("SELECT rowid, snapshot FROM warnings WHERE record_id=?", (before,)).fetchone()
                if not row or not allowed(WarningRecord.model_validate_json(row[1]).student_id or ""):
                    raise AppError(404, "WARNING_NOT_FOUND", "未找到可见记录")
                boundary = row[0]
            rows = db.execute("""SELECT snapshot, review, reviewed_at FROM warnings
                WHERE json_extract(snapshot, '$.warning.status') = 'hit'
                AND COALESCE(json_extract(review,'$.outcome'), 'pending') = ?
                AND (? IS NULL OR rowid < ?) ORDER BY rowid DESC""", (state, boundary, boundary))
            for row in rows:
                record = self._decode(row)
                if not record.student_id or not allowed(record.student_id):
                    continue
                if len(items) == limit:
                    return {"items": items, "next_before": items[-1]["record_id"]}
                items.append(dict(record_id=record.warning.record_id, student_id=record.student_id,
                                  term=record.term, level=record.warning.warning_level, state=state,
                                  version=record.warning.ruleset_version, created_at=record.created_at,
                                  reviewed_at=record.reviewed_at))
        return {"items": items, "next_before": None}

    def review(self, record_id: str, decision: ReviewInput, event: Event,
               allowed: Callable[[str], bool]) -> WarningRecord:
        if event.role != "counselor" or not event.can_review:
            raise AppError(403, "ACCESS_DENIED", "当前账号无复核权限")
        review = WarningReviewRequest(counselor_id=event.actor, outcome=decision.outcome, note=decision.note)
        with closing(self._connect()) as db, audited_write(db, event):
            row = db.execute("SELECT snapshot, review, reviewed_at FROM warnings WHERE record_id=?",
                             (record_id,)).fetchone()
            record = self._decode(row) if row else None
            if not record or not record.student_id or not allowed(record.student_id):
                raise AppError(404, "WARNING_NOT_FOUND", "未找到可见记录")
            event.target, event.version = record_id, record.warning.ruleset_version
            if record.warning.status != "hit" or not record.warning.triggered:
                raise AppError(409, "WARNING_NOT_TRIGGERED", "仅已触发的预警可以复核")
            if record.review:
                if record.review != review:
                    raise AppError(409, "WARNING_ALREADY_REVIEWED", "预警记录已有复核结论")
                event.outcome = "replayed"
                return record
            record.review, record.reviewed_at = review, datetime.now(timezone.utc)
            db.execute("UPDATE warnings SET review=?, reviewed_at=? WHERE record_id=? AND review IS NULL",
                       (review.model_dump_json(), record.reviewed_at.isoformat(), record_id))
            event.outcome = review.outcome
            return record
