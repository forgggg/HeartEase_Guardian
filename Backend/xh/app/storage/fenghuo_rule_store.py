import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from app.domain.fenghuo import RuleSet
from app.domain.fenghuo_draft import RuleDraft, compile_clause
from app.errors import AppError
from app.storage.fenghuo_audit import Event, audited_write


class Publication(BaseModel):
    draft_id: str
    published_by: str
    published_at: datetime
    ruleset: RuleSet


def verify_draft(draft: RuleDraft):
    if not draft.ruleset:
        raise AppError(409, "FENGHUO_DRAFT_BLOCKED", "草稿没有完整可执行的规则集")
    version = f"document-{draft.draft_id}"
    rebuilt = [compile_clause(i, c.candidate, draft.document, draft.filename, version)
               for i, c in enumerate(draft.clauses, 1)]
    if (not rebuilt or rebuilt != draft.clauses or draft.ruleset.version != version
            or draft.ruleset.rules != [c.rule for c in rebuilt]):
        raise AppError(409, "FENGHUO_SOURCE_CONFLICT", "条款原文、规则或版本不一致")


class RuleStore:
    def __init__(self, var_dir: Path) -> None:
        self.path = var_dir / "fenghuo_rules.sqlite3"

    @contextmanager
    def _database(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch(mode=0o600)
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

    def save(self, draft: RuleDraft, event: Event) -> None:
        event.target = draft.draft_id
        event.version = draft.ruleset.version if draft.ruleset else None
        with self._database() as connection, audited_write(connection, event):
            connection.execute("INSERT INTO drafts VALUES (?, ?)", (draft.draft_id, draft.model_dump_json()))

    def get(self, draft_id: str) -> RuleDraft:
        with self._database() as connection:
            row = connection.execute("SELECT document FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone()
        if row is None:
            raise AppError(404, "FENGHUO_DRAFT_NOT_FOUND", "未找到规则草稿")
        return RuleDraft.model_validate_json(row[0])

    def publish(self, draft_id: str, event: Event) -> Publication:
        draft = self.get(draft_id)
        verify_draft(draft)
        publication = Publication(
            draft_id=draft_id, published_by=event.actor,
            published_at=datetime.now(timezone.utc), ruleset=draft.ruleset,
        )
        event.version = draft.ruleset.version
        with self._database() as connection, audited_write(connection, event):
            inserted = connection.execute(
                "INSERT INTO publications(draft_id, snapshot) VALUES (?, ?) ON CONFLICT(draft_id) DO NOTHING",
                (draft_id, publication.model_dump_json()),
            )
            event.outcome = "published" if inserted.rowcount else "replayed"
            row = connection.execute(
                "SELECT snapshot FROM publications WHERE draft_id = ?", (draft_id,)
            ).fetchone()
        return Publication.model_validate_json(row[0])

    def active(self) -> Publication | None:
        if not self.path.exists():
            return None
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            row = connection.execute("""SELECT p.snapshot, d.document FROM publications p
                LEFT JOIN drafts d USING(draft_id) ORDER BY p.seq DESC LIMIT 1""").fetchone()
        if not row:
            return None
        if not row[1]:
            raise ValueError("缺少发布原文")
        published, draft = Publication.model_validate_json(row[0]), RuleDraft.model_validate_json(row[1])
        try:
            verify_draft(draft)
        except AppError as exc:
            raise ValueError("发布原文不一致") from exc
        if published.draft_id != draft.draft_id or published.ruleset != draft.ruleset:
            raise ValueError("发布版与原文规则不一致")
        return published
