"""MySQL 8 chat persistence. A session lock covers a single short transaction only."""

import hashlib
import re
from contextlib import contextmanager
from uuid import uuid4

from pymysql.cursors import Cursor

from ..common import memory_index
from ..common.models import PublishedTurn, SessionState
from ..common.store import MessageConflict, SessionBusy, SessionNotFound, Snapshot, Turn
from .application import Application


class IndexReader:
    """Expose the two read projections used by the shared memory index."""

    def __init__(self, cursor):
        self.cursor = cursor

    def execute(self, sql, args):
        # Only parameterized, internal memory_index.entries/recovery SELECTs reach here.
        sql = re.sub(r":([a-z_]+)", r"%(\1)s", sql).replace("?", "%s")
        sql = re.sub(r"\bposition\b", "turn_no", sql)
        sql = re.sub(r"\bchat_task_subject\b", "cf_memory_subject", sql)
        sql = re.sub(r"\bchat_task\b", "cf_memory_task", sql)
        self.cursor.execute(sql, args)
        return self.cursor


def _turn(row):
    return Turn(
        row["session_id"],
        row["client_message_id"],
        row["request_id"],
        row["version"],
        PublishedTurn.model_validate_json(row["result_json"]) if row["result_json"] else None,
        row["fingerprint"],
    )


def _append(cur, session, source, result):
    if not result.reply:
        return
    subjects = {
        ref.split(":", 1)[1]
        for ref in result.protected_subject_refs
        if re.fullmatch(r"(pc|xh|student):[a-f0-9]{32}", ref)
    }
    if subjects:
        cur.executemany("INSERT INTO chat_subject VALUES (%s,%s)", [(source, sid) for sid in subjects])
    if result.reply.citations:
        # Citations apply to the composed answer, not necessarily to its first subtask.
        cur.execute(
            "INSERT INTO chat_task(request_id,task_id,agent,intent,status) "
            "VALUES (%s,'@reply','changfeng','compose',%s)",
            (source, result.status),
        )
        cur.executemany(
            "INSERT INTO chat_evidence(request_id,task_id,seq,source_type,source_ref,locator) "
            "VALUES (%s,'@reply',%s,%s,%s,%s)",
            [(source, i, c.type, c.source_ref, c.locator) for i, c in enumerate(result.reply.citations, 1)],
        )
    if not result.task_updates or result.memory_kind != "task":
        return
    cur.execute(
        "INSERT INTO chat_memory_summary(source_id,session_id,turn_no) "
        "SELECT %s,%s,COUNT(*) FROM chat_turn WHERE session_id=%s",
        (source, session, session),
    )
    for order, update in enumerate(result.task_updates):
        t = update.digest
        if (
            t.mention
            and t.mention not in (result.approved_message or "")
            and t.mention not in result.reply.text
        ):
            t = t.model_copy(update={"mention": None})
        cur.execute(
            """UPDATE chat_task SET status=%s,resume=NULL WHERE session_id=%s
            AND task_key IN (%s,%s) AND status NOT IN ('superseded','cancelled')""",
            ("cancelled" if t.status == "cancelled" else "superseded", session, t.key, t.replaces),
        )
        cur.execute(
            """INSERT INTO chat_task(request_id,task_id,agent,session_id,task_key,intent,status,
                       digest,resume,task_order) VALUES (%s,%s,'changfeng',%s,%s,%s,%s,%s,%s,%s)""",
            (
                source,
                t.local_id,
                session,
                t.key,
                t.intent,
                t.status,
                t.model_dump_json(exclude_defaults=True),
                update.resume.model_dump_json(exclude_defaults=True) if update.resume else None,
                order,
            ),
        )
        if t.subjects:
            cur.executemany(
                "INSERT INTO chat_task_subject VALUES (%s,%s,%s,%s,%s)",
                [(session, source, t.local_id, ref, t.mention) for ref in t.subjects],
            )


def _redact(cur, session, request):
    cur.execute(
        """WITH RECURSIVE affected(id) AS (
            SELECT request_id FROM chat_turn WHERE session_id=%s AND request_id=%s AND published_at IS NOT NULL
            UNION DISTINCT SELECT recap_id FROM chat_memory_source m JOIN affected a ON m.source_id=a.id
            WHERE m.session_id=%s
        ) SELECT id FROM affected""",
        (session, request, session),
    )
    ids = tuple(r["id"] for r in cur.fetchall())
    if not ids:
        return
    cur.execute(
        "DELETE FROM chat_memory_source WHERE session_id=%s AND (source_id IN %s OR recap_id IN %s)",
        (session, ids, ids),
    )
    for table in ("chat_evidence", "chat_subject", "chat_task"):
        cur.execute(f"DELETE FROM {table} WHERE request_id IN %s", (ids,))
    cur.execute("DELETE FROM chat_memory_summary WHERE source_id IN %s", (ids,))
    cur.execute(
        "UPDATE chat_turn SET result_json=%s,published_at=NULL WHERE request_id IN %s",
        (PublishedTurn(status="denied").model_dump_json(exclude_defaults=True), ids),
    )
    cur.execute("UPDATE chat_session SET state_json='{}',version=version+1 WHERE id=%s", (session,))


def _sources(cur, request, refs):
    if not refs:
        return []
    cur.execute(
        """SELECT s.* FROM chat_turn t JOIN chat_turn s ON s.session_id=t.session_id
                WHERE t.request_id=%s AND s.turn_no<t.turn_no AND s.result_json IS NOT NULL
                AND s.request_id IN %s""",
        (request, tuple(refs)),
    )
    return [_turn(r) for r in cur.fetchall()]


class MySQLChatStore:
    def __init__(self, app: Application, retention_seconds=None):
        self.app = app
        self.retention_seconds = retention_seconds

    def initialize(self):
        self.app.check_schema()
        self.purge_expired()

    def create_session(self, owner_id):
        sid = uuid4().hex
        with self.app.transaction(write=True) as cur:
            cur.execute(
                "INSERT INTO chat_session(id,owner_id,state_json) VALUES (%s,%s,'{}')", (sid, owner_id)
            )
        return sid

    @contextmanager
    def _session(self, owner=None, sid=None, *, request=None):
        with self.app.transaction(write=True) as cur:
            if request:
                cur.execute(
                    "SELECT id,owner_id FROM chat_session WHERE id=(SELECT session_id FROM chat_turn "
                    "WHERE request_id=%s) FOR UPDATE",
                    (request,),
                )
            else:
                cur.execute("SELECT id,owner_id FROM chat_session WHERE id=%s FOR UPDATE", (sid,))
            row = cur.fetchone()
            if not row or (owner is not None and row["owner_id"] != owner):
                raise SessionNotFound
            sid = row["id"]
            if self.retention_seconds:
                cur.execute(
                    "SELECT request_id FROM chat_turn WHERE session_id=%s "
                    "AND published_at<=TIMESTAMPADD(SECOND,%s,NOW(3))",
                    (sid, -self.retention_seconds),
                )
                for old in cur.fetchall():
                    _redact(cur, sid, old["request_id"])
            cur.execute(
                "UPDATE chat_turn SET result_json=%s WHERE session_id=%s AND result_json IS NULL "
                "AND deadline<=NOW(3)",
                (PublishedTurn(status="unavailable").model_dump_json(), sid),
            )
            cur.execute("SELECT version,state_json FROM chat_session WHERE id=%s", (sid,))
            yield cur, cur.fetchone()

    def purge_expired(self):
        if self.retention_seconds:
            with self.app.transaction() as cur:
                cur.execute(
                    "SELECT DISTINCT session_id FROM chat_turn WHERE published_at<=TIMESTAMPADD(SECOND,%s,NOW(3))",
                    (-self.retention_seconds,),
                )
                sessions = cur.fetchall()
            for row in sessions:
                with self._session(sid=row["session_id"]):
                    pass

    def redact_revoked(self, owner_id, turn):
        with self._session(owner_id, turn.session_id) as (cur, _):
            _redact(cur, turn.session_id, turn.request_id)

    def reserve(self, owner_id, session_id, message, timeout):
        fingerprint = hashlib.sha256(message.model_dump_json().encode()).hexdigest()
        with self._session(owner_id, session_id) as (cur, session):
            cur.execute(
                "SELECT * FROM chat_turn WHERE session_id=%s AND client_message_id=%s",
                (session_id, message.client_message_id),
            )
            row = cur.fetchone()
            if row:
                if row["fingerprint"] != fingerprint:
                    raise MessageConflict
                return _turn(row), False
            cur.execute("SELECT 1 FROM chat_turn WHERE pending_session=%s", (session_id,))
            if cur.fetchone():
                raise SessionBusy
            rid = uuid4().hex
            cur.execute(
                """INSERT INTO chat_turn(session_id,client_message_id,request_id,fingerprint,version,deadline)
                         VALUES (%s,%s,%s,%s,%s,TIMESTAMPADD(MICROSECOND,%s,NOW(3)))""",
                (
                    session_id,
                    message.client_message_id,
                    rid,
                    fingerprint,
                    session["version"],
                    int(timeout * 1e6),
                ),
            )
            return Turn(
                session_id, message.client_message_id, rid, session["version"], None, fingerprint
            ), True

    def get_turn(self, request_id):
        with self._session(request=request_id) as (cur, _):
            cur.execute("SELECT * FROM chat_turn WHERE request_id=%s", (request_id,))
            return _turn(cur.fetchone())

    def sources(self, owner_id, request_id, refs):
        with self._session(owner_id, request=request_id) as (cur, _):
            return _sources(cur, request_id, refs)

    def _index(self, owner_id, turn, read, *args):
        with self._session(owner_id, turn.session_id) as (cur, session):
            if session["version"] != turn.version:
                raise MessageConflict
            with cur.connection.cursor(Cursor) as reader:
                return read(IndexReader(reader), turn.session_id, *args)

    def memory_entries(self, owner_id, turn, query, limit):
        return self._index(owner_id, turn, memory_index.entries, query, limit)

    def recover_task(self, owner_id, turn, source, key):
        return self._index(owner_id, turn, memory_index.recovery, source, key)

    def finish(self, turn, result):
        with self._session(sid=turn.session_id) as (cur, session):
            if session["version"] != turn.version:
                result = PublishedTurn(status="unavailable")
            if result.memory_sources:
                sources = _sources(cur, turn.request_id, result.memory_sources)
                if len(sources) != len(result.memory_sources) or any(
                    not result.can_reference(s.result) for s in sources
                ):
                    result = PublishedTurn(status="denied")
            cur.execute(
                "UPDATE chat_turn SET result_json=%s,published_at=NOW(3) "
                "WHERE session_id=%s AND request_id=%s AND version=%s AND result_json IS NULL",
                (
                    result.model_dump_json(exclude={"session_update"}),
                    turn.session_id,
                    turn.request_id,
                    turn.version,
                ),
            )
            if cur.rowcount and session["version"] == turn.version:
                _append(cur, turn.session_id, turn.request_id, result)
                if result.memory_sources:
                    cur.executemany(
                        "INSERT INTO chat_memory_source VALUES (%s,%s,%s)",
                        [(turn.session_id, source, turn.request_id) for source in result.memory_sources],
                    )
                state = result.session_update
                cur.execute(
                    "UPDATE chat_session SET version=version+1,state_json=COALESCE(%s,state_json) WHERE id=%s",
                    (state.model_dump_json() if state is not None else None, turn.session_id),
                )

    def snapshot(self, owner_id, session_id, limit=None):
        with self._session(owner_id, session_id) as (cur, session):
            cur.execute(
                "SELECT * FROM chat_turn WHERE session_id=%s AND result_json IS NOT NULL ORDER BY turn_no DESC"
                + (" LIMIT %s" if limit is not None else ""),
                (session_id, limit) if limit is not None else (session_id,),
            )
            return Snapshot(
                session["version"],
                SessionState.model_validate_json(session["state_json"]),
                [_turn(row) for row in reversed(cur.fetchall())],
            )

    def sync_receipts(self, owner, fingerprints, acknowledge):
        with self.app.transaction(write=True) as cur:
            cur.execute("SELECT actor_id FROM app_actor WHERE actor_id=%s FOR UPDATE", (owner,))
            if not cur.fetchone():
                raise PermissionError
            cur.execute("SELECT fingerprint,event_id,seen FROM fenghuo_receipt WHERE owner=%s", (owner,))
            existing = {row["fingerprint"]: row for row in cur.fetchall()}
            for old in existing.keys() - fingerprints:
                cur.execute("DELETE FROM fenghuo_receipt WHERE owner=%s AND fingerprint=%s", (owner, old))
            for fp in fingerprints - existing.keys():
                event = uuid4().hex
                cur.execute(
                    "INSERT INTO fenghuo_receipt(owner,fingerprint,event_id) VALUES (%s,%s,%s)",
                    (owner, fp, event),
                )
                existing[fp] = dict(event_id=event, seen=False)
            if acknowledge:
                cur.execute(
                    "UPDATE fenghuo_receipt SET seen=1 WHERE owner=%s AND event_id=%s", (owner, acknowledge)
                )
            return {
                fp: (
                    existing[fp]["event_id"],
                    bool(existing[fp]["seen"]) or existing[fp]["event_id"] == acknowledge,
                )
                for fp in fingerprints
            }
