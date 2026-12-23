"""Directory read model. Only an approved, live per-student grant can join a published row."""

import asyncio
import hashlib
import json
import re
from uuid import uuid4

import httpx

from ..common.identity import Principal
from ..xh.app.data.mysql_source import MySQLAcademicDataSource
from .application import Application, DatabaseUnavailable
from .mysql import ConfigurationError

DIRECTORY = "student.directory"
ACADEMIC = "academic.summary"
ACTOR = """SELECT a.actor_id,a.display_name,a.organization,a.revision
 FROM app_actor a JOIN actor_role r ON r.actor_id=a.actor_id AND r.role_id='counselor'
 WHERE a.actor_id=%s AND a.actor_kind='staff' AND a.enabled=1"""
SCOPE = """
 FROM student_access_scope s
 JOIN app_actor a ON s.actor_id=a.actor_id AND a.enabled=1 AND a.actor_kind='staff'
 JOIN actor_role r ON r.actor_id=s.actor_id AND r.role_id='counselor'
 JOIN access_policy p ON p.role_id=r.role_id AND p.operation='select' AND p.resource_code=s.resource_code
 JOIN data_publish_version v ON v.domain='directory' AND v.batch_id=s.directory_batch
 JOIN school_import_batch b ON b.batch_id=v.batch_id AND b.source_cutoff<=NOW(3) AND b.expires_at>NOW(3)
 JOIN counselor_assignment_candidate m ON m.batch_id=b.batch_id AND m.student_id=s.student_id
 JOIN student_enrollment e ON e.student_id=m.student_id AND e.effective_from=m.effective_from
 """
LIVE = """ WHERE s.actor_id=%s AND s.grant_revision=a.revision AND s.valid_from<=NOW(3) AND s.revoked_at IS NULL
            AND (s.valid_until IS NULL OR s.valid_until>NOW(3))"""


def version(cur):
    cur.execute("""SELECT b.batch_id,b.source_cutoff,b.expires_at FROM data_publish_version v
        JOIN school_import_batch b ON b.batch_id=v.batch_id WHERE v.domain='directory'
        AND b.source_cutoff<=NOW(3) AND b.expires_at>NOW(3)""")
    row = cur.fetchone()
    if not row:
        raise DatabaseUnavailable("目录缺少有效批次")
    return row


def _eligible(cur, actor, ids, resource):
    if not ids:
        return set()
    cur.execute(
        "SELECT DISTINCT s.student_id" + SCOPE + LIVE + " AND s.resource_code=%s AND s.student_id IN %s",
        (actor, resource, tuple(ids)),
    )
    return {r["student_id"] for r in cur.fetchall()}


class DatabaseIdentity:
    def __init__(self, app: Application):
        self.app = app

    def lookup(self, actor_id):
        with self.app.transaction() as cur:
            cur.execute(ACTOR, (actor_id,))
            actor = cur.fetchone()
            if not actor or actor["actor_id"] != actor_id:
                return None
            batch = version(cur)
            cur.execute(
                "SELECT DISTINCT s.student_id,s.resource_code"
                + SCOPE
                + LIVE
                + " ORDER BY s.student_id,s.resource_code LIMIT 5001",
                (actor_id,),
            )
            rows = cur.fetchall()
            if len(rows) > 5000:
                raise DatabaseUnavailable("授权范围超过单次核验上限")
        ids = {r["student_id"] for r in rows if r["resource_code"] == DIRECTORY}
        if len(ids) > 1000:
            raise DatabaseUnavailable("授权学生数超过工作台核验上限")
        permissions = {
            r["resource_code"]
            for r in rows
            if r["student_id"] in ids and r["resource_code"] in {"contact.read", "profile.support"}
        }
        stamp = json.dumps([actor["revision"], batch["batch_id"], rows], sort_keys=True)
        revision = int.from_bytes(hashlib.sha256(stamp.encode()).digest()[:8], "big")
        return Principal(
            actor_id,
            actor["display_name"],
            actor["organization"],
            "counselor",
            revision,
            frozenset(ids),
            frozenset(permissions),
        )


def _overview(cur, student, period, term=None):
    if term:
        where, args = "t.term=%s", (term,)
    elif period == "current":
        where, args = "CURRENT_DATE BETWEEN t.starts_on AND t.ends_on", ()
    elif period == "previous":
        # Determine the requested calendar term independently of the student's facts.
        where, args = "t.ends_on=(SELECT MAX(ends_on) FROM academic_term WHERE ends_on<CURRENT_DATE)", ()
    elif period == "latest":
        where, args = "t.starts_on<=CURRENT_DATE", ()
    else:
        return None
    cur.execute(
        """SELECT t.term,t.starts_on,f.average_score,f.gpa,f.rank_text,f.cet4,f.cet6,f.earned_credits,
        f.data_as_of FROM academic_term t LEFT JOIN academic_term_fact f ON t.term=f.term AND f.student_id=%s
        WHERE """
        + where
        + (" AND f.data_as_of IS NOT NULL" if period == "latest" and not term else "")
        + " ORDER BY t.starts_on DESC,t.term LIMIT 2",
        (student["student_id"], *args),
    )
    rows = cur.fetchall()
    if (
        not rows
        or not rows[0]["data_as_of"]
        or (len(rows) > 1 and (period != "latest" or rows[0]["starts_on"] == rows[1]["starts_on"]))
    ):
        return None
    fact = rows[0]
    fields = {
        key: float(fact[key]) if fact[key] is not None else None
        for key in ("average_score", "gpa", "earned_credits")
    }
    fields.update(
        rank=fact["rank_text"],
        cet4=fact["cet4"],
        cet6=fact["cet6"],
        expected_credits=None,
        absence_count=None,
        failed_courses=None,
    )
    return dict(
        student,
        **fields,
        term=fact["term"],
        source_kind="mysql",
        requested_term=fact["term"] if term or period != "latest" else None,
        period_matches=True,
        data_as_of=fact["data_as_of"].isoformat(),
        missing_fields=[key for key, value in fields.items() if value is None],
    )


def _query(cur, actor, domain, op, fields, batch):
    resource = ACADEMIC if domain == "academic" and op not in {"profile", "resolve"} else DIRECTORY
    if op == "contact_visibility":
        resource = "contact.read"
    if op in {"visibility", "contact_visibility", "roster"}:
        ids = fields["student_ids"]
        if len(ids) > 100 or len(set(ids)) != len(ids):
            return 403, {}, resource
        visible = _eligible(cur, actor, ids, DIRECTORY)
        if resource != DIRECTORY:
            visible &= _eligible(cur, actor, ids, resource)
        if op in {"visibility", "contact_visibility"}:
            return 200, {"student_ids": sorted(visible)}, resource
        if not ids or visible != set(ids):
            return 403, {}, DIRECTORY
    if op == "resolve":
        ref = fields["student_ref"]
        column = "s.student_id" if re.fullmatch("[a-f0-9]{32}", ref) else "e.student_name"
        if re.fullmatch("[0-9]{10}", ref):
            column = "i.student_number"
        join = (
            " JOIN source_identity_mapping i ON i.student_id=s.student_id " if column.startswith("i.") else ""
        )
        cur.execute(
            "SELECT DISTINCT s.student_id, e.class_name"
            + SCOPE
            + join
            + LIVE
            + " AND s.resource_code=%s AND "
            + column
            + "=%s LIMIT 2",
            (actor, DIRECTORY, ref),
        )
        rows = cur.fetchall()
        if len(rows) > 1:
            return 409, {}, DIRECTORY
        names = {r["student_id"]: r["class_name"] or "" for r in rows}
        return 200, dict(student_ids=list(names), class_names=names), DIRECTORY
    if op not in {"profile", "roster", "overview"}:
        return 404, {}, resource
    if op != "roster":
        ids = [fields["student_id"]]
    number = op == "roster" and fields.get("include_number") is True
    if op == "overview" and not _eligible(cur, actor, ids, ACADEMIC):
        return 403, {}, ACADEMIC
    projection = "s.student_id,e.student_name AS name,COALESCE(e.class_name,'') AS class_name"
    if op == "profile":
        projection += ",COALESCE(e.major_name,'') AS major,COALESCE(e.college_name,'') AS college"
    join = ""
    if number:
        projection += ",i.student_number"
        join = " JOIN source_identity_mapping i ON i.student_id=s.student_id "
    cur.execute(
        "SELECT DISTINCT "
        + projection
        + SCOPE
        + join
        + LIVE
        + " AND s.resource_code=%s AND s.student_id IN %s ORDER BY s.student_id",
        (actor, DIRECTORY, tuple(ids)),
    )
    rows = list(cur.fetchall())
    if len(rows) != len(ids):
        return 403, {}, resource
    if op == "roster":
        return 200, rows, DIRECTORY
    row = rows[0]
    if op == "overview":
        result = _overview(cur, row, fields.get("period"), fields.get("term"))
        return (200, result, ACADEMIC) if result else (404, {}, ACADEMIC)
    if op == "profile":
        row["source_kind"] = "mysql"
        row["profile_as_of"] = batch["source_cutoff"].date().isoformat()
    # No approved phone, email or support source. Leave these fields absent.
    return 200, row, resource


class Directory:
    def __init__(self, app):
        self.app = app

    def freshness(self):
        with self.app.transaction() as cur:
            batch = version(cur)
            return {key: batch[key].isoformat() + "+08:00" for key in ("source_cutoff", "expires_at")}

    def read(self, actor, domain, op, request_id, **fields):
        if op == "visibility" and fields.get("student_ids") == []:
            # A readiness probe never reads students or writes an audit event.
            with self.app.transaction() as cur:
                version(cur)
                cur.execute(ACTOR, (actor,))
                row = cur.fetchone()
                if not row or row["actor_id"] != actor:
                    return 403, {}
                return 200, {"student_ids": []}
        with self.app.transaction(write=True) as cur:
            batch = version(cur)
            cur.execute(ACTOR, (actor,))
            account = cur.fetchone()
            if not account or account["actor_id"] != actor:
                status, payload, resource = 403, {}, DIRECTORY
            else:
                status, payload, resource = _query(cur, actor, domain, op, fields, batch)
            cur.execute(
                """INSERT INTO data_access_audit
                  (request_id,actor_id,service_code,operation,resource_code,decision,reason_code,data_version)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    request_id if re.fullmatch("[a-f0-9]{32}", request_id) else uuid4().hex,
                    actor,
                    domain,
                    op,
                    resource,
                    "denied" if status == 403 else "allowed",
                    str(status),
                    batch["batch_id"],
                ),
            )
            return status, payload


class DirectoryTransport(httpx.AsyncBaseTransport):
    """Private in-process service boundary. No network route or implicit Mock fallback."""

    def __init__(self, app=None, *, directory=None):
        self.directory = directory if directory is not None else Directory(app)

    async def handle_async_request(self, request):
        path = request.url.path.split("/", 4)
        if len(path) != 5 or path[1:3] != ["internal", "v1"] or path[3] not in {"academic", "career"}:
            return httpx.Response(404)
        args = json.loads(request.content)
        actor, rid = args.pop("counselor_id"), args.pop("request_id")
        try:
            if path[3:] == ["academic", "overview"]:
                source = MySQLAcademicDataSource(self.directory, actor, rid)
                status, body = await asyncio.to_thread(source.overview, **args)
            else:
                status, body = await asyncio.to_thread(
                    self.directory.read, actor, path[3], path[4], rid, **args
                )
            return httpx.Response(status, json=body)
        except (DatabaseUnavailable, ConfigurationError):
            return httpx.Response(503)
