import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from app.domain.fenghuo import RuleSet
from app.domain.fenghuo_draft import RuleDraft
from app.errors import AppError


class Publication(BaseModel):
    draft_id: str
    published_by: str
    published_at: datetime
    ruleset: RuleSet


class RuleStore:
    def __init__(self, var_dir: Path) -> None:
        self.path = var_dir / "fenghuo_rules.sqlite3"

    @contextmanager
    def _database(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, isolation_level=None)
        try:
            connection.execute("""CREATE TABLE IF NOT EXISTS drafts (
                draft_id TEXT PRIMARY KEY, document TEXT NOT NULL
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS publications (
                seq INTEGER PRIMARY KEY, draft_id TEXT UNIQUE NOT NULL, snapshot TEXT NOT NULL
            )""")
            yield connection
        finally:
            connection.close()

    def save(self, draft: RuleDraft) -> None:
        with self._database() as connection:
            connection.execute("INSERT INTO drafts VALUES (?, ?)", (draft.draft_id, draft.model_dump_json()))

    def get(self, draft_id: str) -> RuleDraft:
        with self._database() as connection:
            row = connection.execute("SELECT document FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone()
        if row is None:
            raise AppError(404, "FENGHUO_DRAFT_NOT_FOUND", "未找到规则草稿")
        return RuleDraft.model_validate_json(row[0])

    def publish(self, draft_id: str, administrator: str) -> Publication:
        draft = self.get(draft_id)
        if draft.ruleset is None:
            raise AppError(409, "FENGHUO_DRAFT_BLOCKED", "草稿没有完整可执行的规则集")
        publication = Publication(
            draft_id=draft_id, published_by=administrator,
            published_at=datetime.now(timezone.utc), ruleset=draft.ruleset,
        )
        with self._database() as connection:
            connection.execute(
                "INSERT INTO publications(draft_id, snapshot) VALUES (?, ?) ON CONFLICT(draft_id) DO NOTHING",
                (draft_id, publication.model_dump_json()),
            )
            row = connection.execute(
                "SELECT snapshot FROM publications WHERE draft_id = ?", (draft_id,)
            ).fetchone()
        return Publication.model_validate_json(row[0])

    def active(self) -> Publication | None:
        with self._database() as connection:
            row = connection.execute("SELECT snapshot FROM publications ORDER BY seq DESC LIMIT 1").fetchone()
        return Publication.model_validate_json(row[0]) if row else None
