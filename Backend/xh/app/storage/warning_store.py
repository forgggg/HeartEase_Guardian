import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from app.errors import AppError
from app.schemas.fenghuo import WarningReviewRequest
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
        with closing(self._connect()) as connection, connection:
            if is_analysis:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    """SELECT warnings.snapshot FROM analysis_warnings
                       JOIN warnings USING (record_id) WHERE analysis_warnings.request_id = ?""",
                    (record.request_id,),
                ).fetchone()
                if row is not None:
                    previous = WarningRecord.model_validate_json(row[0])
                    if (previous.student_id, previous.term) != (record.student_id, record.term):
                        raise AppError(409, "REQUEST_ID_CONFLICT", "request_id已被其他分析任务使用")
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
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT snapshot, review, reviewed_at FROM warnings WHERE record_id = ?",
                (record_id,),
            ).fetchone()
        if row is None:
            raise AppError(404, "WARNING_NOT_FOUND", "未找到预警记录")
        record = WarningRecord.model_validate_json(row[0])
        if row[1] is not None:
            record.review = WarningReviewRequest.model_validate_json(row[1])
            record.reviewed_at = datetime.fromisoformat(row[2])
        return record

    def review(self, record_id: str, review: WarningReviewRequest) -> WarningRecord:
        with closing(self._connect()) as connection:
            connection.execute(
                """UPDATE warnings SET review = ?, reviewed_at = ?
                WHERE record_id = ? AND review IS NULL""",
                (review.model_dump_json(), datetime.now(timezone.utc).isoformat(), record_id),
            )
        record = self.get(record_id)
        if record.review != review:
            raise AppError(409, "WARNING_ALREADY_REVIEWED", "预警记录已有复核结论")
        return record
