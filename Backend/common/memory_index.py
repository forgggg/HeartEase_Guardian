"""SQLite projections of approved tasks. All writes share the chat turn's transaction."""
import sqlite3

from ..intent.models import IntentTask, SessionQuery
from .models import PublishedTurn
from .session_memory import AnalysisScope, SegmentEntry, TaskDigest

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_memory_summary (
    source_id TEXT PRIMARY KEY REFERENCES chat_turn(request_id),
    session_id TEXT NOT NULL REFERENCES chat_session(id),
    segment INTEGER NOT NULL,
    turn_no INTEGER NOT NULL,
    UNIQUE (session_id, turn_no)
);
CREATE TABLE IF NOT EXISTS chat_task (
    source_id TEXT NOT NULL REFERENCES chat_memory_summary(source_id) ON DELETE CASCADE,
    local_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    task_key TEXT NOT NULL,
    intent TEXT NOT NULL,
    status TEXT NOT NULL,
    digest TEXT NOT NULL,
    resume TEXT,
    PRIMARY KEY (source_id, local_id)
);
CREATE INDEX IF NOT EXISTS chat_task_key ON chat_task(session_id, task_key);
CREATE INDEX IF NOT EXISTS chat_task_topic ON chat_task(session_id, intent, source_id);
CREATE TABLE IF NOT EXISTS chat_task_subject (
    source_id TEXT NOT NULL,
    local_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    subject_ref TEXT NOT NULL,
    mention TEXT,
    PRIMARY KEY (source_id, local_id, subject_ref),
    FOREIGN KEY (source_id, local_id) REFERENCES chat_task(source_id, local_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS chat_subject_alias ON chat_task_subject(session_id, mention, subject_ref);
CREATE INDEX IF NOT EXISTS chat_subject_history ON chat_task_subject(session_id, subject_ref, source_id);
CREATE INDEX IF NOT EXISTS chat_recap_source ON chat_memory_source(recap_id);
"""


def append(db: sqlite3.Connection, session: str, source: str, result: PublishedTurn) -> None:
    if not result.task_updates or not result.reply or result.memory_kind != "task":
        return
    # Position within this session includes courtesy, failed and redacted slots. Numbers never shift.
    number = db.execute("SELECT count(*) FROM chat_turn WHERE session_id=?", (session,)).fetchone()[0]
    db.execute("INSERT INTO chat_memory_summary VALUES (?, ?, ?, ?)", (source, session, (number - 1) // 6, number))
    for update in result.task_updates:
        t = update.digest
        if t.mention and t.mention not in result.approved_message and t.mention not in result.reply.text:
            t = t.model_copy(update={"mention": None})
        # Terminal markers remain on old rows so expiring an amendment cannot revive a stale task.
        db.execute("""UPDATE chat_task SET status=?, resume=NULL
                      WHERE session_id=? AND task_key IN (?, ?) AND status NOT IN ('superseded','cancelled')""",
                   ("cancelled" if t.status == "cancelled" else "superseded", session, t.key, t.replaces))
        db.execute("INSERT INTO chat_task VALUES (?,?,?,?,?,?,?,?)", (
            source, t.local_id, session, t.key, t.intent, t.status, t.model_dump_json(exclude_defaults=True),
            update.resume.model_dump_json(exclude_defaults=True) if update.resume else None,
        ))
        db.executemany("INSERT INTO chat_task_subject VALUES (?,?,?,?,?)",
                       [(source, t.local_id, session, ref, t.mention) for ref in t.subjects])


def _analysis_rows(db: sqlite3.Connection, session: str, scope: AnalysisScope, limit: int):
    # Keep the latest decision (including cancellation) per student and domain, and a
    # separate source proving the name. A newer unrelated topic cannot evict them.
    names = scope.query.names
    return db.execute("""
        WITH selected AS (
            SELECT DISTINCT subject_ref FROM chat_task_subject
            WHERE session_id=:sid AND (
                (:by_name AND mention IN (:first,:second)) OR
                (NOT :by_name AND (:active IS NULL OR subject_ref=:active))
            )
        ), ranked AS (
            SELECT m.source_id, s.mention,
                   row_number() OVER (PARTITION BY s.subject_ref,t.intent ORDER BY m.turn_no DESC,t.rowid DESC) AS recent,
                   row_number() OVER (PARTITION BY s.subject_ref,s.mention ORDER BY m.turn_no DESC) AS named
            FROM chat_task_subject s JOIN selected USING(subject_ref)
            JOIN chat_task t USING(source_id,local_id)
            JOIN chat_memory_summary m ON m.source_id=t.source_id
            WHERE s.session_id=:sid AND t.intent IN ('academic_review','academic_risk','career_advice','warning_lookup')
        )
        SELECT source_id, segment, turn_no FROM chat_memory_summary m
        WHERE m.session_id=:sid AND (m.source_id IN (
            SELECT source_id FROM ranked WHERE recent=1 OR (mention IS NOT NULL AND named=1)
        ) OR (:pending AND EXISTS (
            SELECT 1 FROM chat_task t WHERE t.source_id=m.source_id AND t.status IN ('pending','no_evidence')
        ))) ORDER BY turn_no DESC LIMIT :limit
    """, {"sid": session, "by_name": bool(names), "first": names[0] if names else None,
          "second": names[1] if len(names) == 2 else None, "active": scope.active,
          "pending": scope.query.purpose == "checklist", "limit": limit})


def entries(db: sqlite3.Connection, session: str, query: SessionQuery | AnalysisScope, limit: int) -> list[SegmentEntry]:
    """Select bounded source projections. This function never reads a transcript."""
    if isinstance(query, AnalysisScope):
        rows = _analysis_rows(db, session, query, limit)
        result = {r[0]: SegmentEntry(segment=r[1], turn=r[2], source_id=r[0], tasks=[]) for r in rows}
    elif query.turn:
        order = "DESC" if query.turn == -1 else "ASC"
        row = db.execute(f"""SELECT request_id FROM chat_turn WHERE session_id=? AND result_json IS NOT NULL
                              ORDER BY position {order} LIMIT 1 OFFSET ?""",
                         (session, max(0, query.turn - 1))).fetchone()
        if not row:
            return []
        # A legacy turn may have no task index. Its original message still has a stable position.
        number = query.turn if query.turn > 0 else db.execute(
            "SELECT count(*) FROM chat_turn WHERE session_id=? AND result_json IS NOT NULL", (session,)
        ).fetchone()[0]
        result = {row[0]: SegmentEntry(segment=(number - 1) // 6, turn=number, source_id=row[0], tasks=[])}
    else:
        args = {"sid": session, "topic": query.topic, "name": query.name, "limit": limit}
        where = ["m.session_id=:sid"]
        if query.operation == "pending":
            where.append("""EXISTS (SELECT 1 FROM chat_task t WHERE t.source_id=m.source_id
                          AND t.status IN ('pending','partial','no_evidence'))""")
        if query.operation == "subjects":
            where.append("EXISTS (SELECT 1 FROM chat_task_subject s WHERE s.source_id=m.source_id)")
        if query.operation == "restore":
            # Include explicit mentions to resolve a pronoun used in a later task.
            where.append("""m.source_id IN (
                SELECT t.source_id FROM chat_task t WHERE t.session_id=:sid
                AND (:topic IS NULL OR t.intent=:topic)
                AND (:name IS NULL OR t.source_id IN (
                    SELECT s.source_id FROM chat_task_subject s WHERE s.session_id=:sid AND s.subject_ref IN (
                        SELECT a.subject_ref FROM chat_task_subject a WHERE a.session_id=:sid AND a.mention=:name)))
                UNION SELECT source_id FROM chat_task_subject WHERE session_id=:sid AND mention=:name)""")
        rows = db.execute(f"""SELECT source_id, segment, turn_no FROM chat_memory_summary m
                            WHERE {' AND '.join(where)} ORDER BY turn_no DESC LIMIT :limit""", args)
        result = {r[0]: SegmentEntry(segment=r[1], turn=r[2], source_id=r[0], tasks=[]) for r in rows}
    if result:
        slots = ",".join("?" for _ in result)
        rows = db.execute(f"""SELECT source_id, status, digest FROM chat_task WHERE session_id=?
                              AND source_id IN ({slots}) ORDER BY rowid""", (session, *result))
        for source, status, raw in rows:
            digest = TaskDigest.model_validate_json(raw)
            digest.status = status
            result[source].tasks.append(digest)
    return sorted(result.values(), key=lambda e: e.turn)


def recovery(db: sqlite3.Connection, session: str, source: str, key: str) -> IntentTask | None:
    row = db.execute("""SELECT resume FROM chat_task WHERE session_id=? AND source_id=? AND task_key=?
                        AND status IN ('completed','partial','pending')""", (session, source, key)).fetchone()
    return IntentTask.model_validate_json(row[0]) if row and row[0] else None
