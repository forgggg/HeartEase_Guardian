"""Live, bounded reads of the authorized test directory. No source writes or local copies."""
import hashlib
import hmac
import json
import os
import re
import time
from pathlib import Path

import pymysql
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

from ..common.config import read_policy_json
from ..common.identity import Principal
from .application import DatabaseUnavailable
from .mysql import ConfigurationError, DataSource, read_only

FIELDS = frozenset({"name", "student_number", "class_name", "college", "major"})
# Both assignment and person links must still hold at the time of each SELECT.
# Explicit byte equality avoids cross-table collation conversions and numeric coercion.
TEACHER = "LEFT(SHA2(CONCAT('teacher:',q.col_id,':',q.col_personal_id),256),32)"
STUDENT = "LEFT(SHA2(CONCAT('student:',s.col_id,':',p.col_id,':',s.col_personal_id),256),32)"
MEMBERS = """
 FROM user_tbl_personal_info q
 JOIN user_tbl_teacher_info t ON t.col_person_id=q.col_id
 JOIN user_tbl_student_info s ON CAST(s.col_instructor AS BINARY)=CAST(q.col_personal_id AS BINARY)
 JOIN user_tbl_personal_info p ON p.col_id=s.col_person_id
 WHERE q.col_personal_id REGEXP '^[0-9]+$'
 AND (SELECT COUNT(*) FROM user_tbl_teacher_info u WHERE u.col_person_id=q.col_id)=1
 AND NOT EXISTS (SELECT 1 FROM user_tbl_student_info z WHERE z.col_person_id=q.col_id AND z.col_in_school=1)
 AND s.col_in_school=1
 AND s.col_personal_id REGEXP '^[0-9]{10}$'
 AND CAST(p.col_personal_id AS BINARY)=CAST(s.col_personal_id AS BINARY)
 AND TRIM(p.col_name)<>''"""
# This query is only used by the offline credential provisioning tool.
CHOOSE_GROUP = ("SELECT q.col_id," + TEACHER + ",COUNT(*) AS n" + MEMBERS +
                " GROUP BY q.col_id,q.col_personal_id HAVING n BETWEEN 1 AND %s ORDER BY n DESC,q.col_id LIMIT 1")
KEYS = "SELECT s.col_id," + STUDENT
BOUND = MEMBERS + " AND q.col_id=%s AND " + TEACHER + "=%s"
CHECK = KEYS + BOUND + " AND 1=0"
PROFILE = ",COALESCE(s.col_major,''),COALESCE(s.col_college,'')"
LABEL = ",p.col_name,COALESCE(s.col_class,'')"


def endpoint(source: DataSource) -> str:
    if source.database != "yiban":
        raise ConfigurationError("只支持指定的 yiban 测试来源")
    return hashlib.sha256(f"{source.host}:{source.port}/{source.database}".encode()).hexdigest()


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    mode: str = Field(pattern="^yiban_test$")
    actor: str = Field(pattern=r"^yiban_[a-f0-9]{16}$")
    token_digest: str = Field(pattern=r"^[a-f0-9]{64}$", repr=False)
    grant_nonce: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$", repr=False)
    source: str = Field(pattern=r"^[a-f0-9]{64}$")
    teacher_id: PositiveInt
    teacher_ref: str = Field(pattern=r"^[a-f0-9]{32}$")
    rows: dict[str, PositiveInt] = Field(min_length=1, max_length=20)
    fields: list[str]
    enabled: bool
    expires: PositiveInt

    @model_validator(mode="after")
    def validate_scope(self):
        if (len(set(self.rows.values())) != len(self.rows) or any(
                not re.fullmatch("[a-f0-9]{32}", key) for key in self.rows)
                or frozenset(self.fields) != FIELDS or len(self.fields) != len(FIELDS)):
            raise ValueError("无效的联调授权记录")
        return self

    def with_token(self, token: str) -> "Binding":
        if not token.strip() or token != token.strip():
            raise ValueError("联调口令不能为空或含首尾空白")
        return self.model_copy(update={
            "grant_nonce": self.grant_nonce or self.token_digest,
            "token_digest": hashlib.sha256(token.encode()).hexdigest(),
        })

    def _version(self, nonce: str) -> int:
        # Legacy SQLite records included the initial random token digest in this
        # slot. Freeze it as a nonce on first rotation. Only token_digest can log in.
        fields = self.model_dump(exclude={"grant_nonce"})
        fields["token_digest"] = nonce
        state = json.dumps(fields, sort_keys=True)
        return int.from_bytes(hashlib.sha256(state.encode()).digest()[:8], "big")

    @property
    def revision(self) -> int:
        return self._version(self.grant_nonce or self.token_digest)

    @property
    def login_revision(self) -> int:
        return self._version(self.token_digest)


def select_group(source, *, limit: int, plaintext: bool):
    """Return internal bindings only. Never use instructor names or expand by class."""
    endpoint(source)
    if not 1 <= limit <= 20:
        raise ValueError("联调人数范围错误")
    with read_only(source, plaintext_yiban_test=plaintext) as cur:
        cur.execute(CHOOSE_GROUP, (limit,))
        group = cur.fetchone()
        if not group:
            raise ValueError("未找到合适的小规模测试带班组")
        teacher, teacher_ref, count = group
        cur.execute(KEYS + BOUND + " ORDER BY s.col_id LIMIT 21", (teacher, teacher_ref))
        rows = {ref: pk for pk, ref in cur.fetchall()}
        if len(rows) != count or count > limit:
            raise ValueError("带班关系变化，请重新核验")
    return teacher, teacher_ref, rows


class YibanDirectory:
    """The public principal is an upper bound; each data read intersects the live assignment."""
    def __init__(self, source: DataSource, grant_file: Path, *, plaintext: bool = False):
        self.source = source
        self.grant_file = grant_file
        self.plaintext = plaintext
        self.actor = self.binding().actor

    def binding(self) -> Binding:
        try:
            info = self.grant_file.stat()
            if (self.grant_file.is_symlink() or not self.grant_file.is_file()
                    or os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077)):
                raise ValueError
            binding = Binding.model_validate(read_policy_json(self.grant_file))
            if binding.source != endpoint(self.source):
                raise ValueError
            return binding
        except (OSError, ValueError, TypeError):
            raise ConfigurationError("联调授权文件缺失、权限过宽或来源不符") from None

    def _current(self, actor):
        grant = self.binding()
        if (not grant.enabled or grant.expires <= time.time()
                or self.actor != actor or grant.actor != actor):
            return None
        return grant

    def verify(self, token: str):
        grant = self._current(self.actor)
        if grant and hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), grant.token_digest):
            return grant.actor
        return None

    def lookup(self, actor_id: str):
        grant = self._current(actor_id)
        if grant:
            return Principal(actor_id, "联调辅导员", "远端测试库 · 只读", "counselor", grant.revision,
                             frozenset(grant.rows), frozenset(),
                             login_revision=grant.login_revision)
        return None

    def _select(self, statement, parameters):
        try:
            with read_only(self.source, plaintext_yiban_test=self.plaintext) as cur:
                cur.execute(statement, parameters)
                return cur.fetchall()
        except (pymysql.MySQLError, OSError, ValueError):
            raise DatabaseUnavailable("远端测试目录暂时不可用") from None

    def check(self):
        grant = self._current(self.actor)
        if not grant:
            raise DatabaseUnavailable("联调授权未生效")
        self._select(CHECK, (grant.teacher_id, grant.teacher_ref))

    def read(self, actor, domain, op, request_id, **fields):
        grant = self._current(actor)
        if not grant or domain != "career":
            return 403, {}
        if op == "visibility" and fields.get("student_ids") == []:
            self.check()
            return 200, {"student_ids": []}
        if op in {"contacts", "contact_visibility", "fenghuo", "fenghuo/screen"}:
            return 403, {}
        if op not in {"visibility", "resolve", "roster", "profile"}:
            return 404, {}
        keys = grant.rows
        extra, predicate, params = "", "", []
        if op == "resolve":
            ref = fields.get("student_ref")
            if not isinstance(ref, str) or not 1 <= len(ref) <= 32:
                return 403, {}
            if re.fullmatch("[a-f0-9]{32}", ref):
                ids = [ref] if ref in keys else []
            else:
                ids = list(keys)
                field = "s.col_personal_id" if re.fullmatch("[0-9]{10}", ref) else "p.col_name"
                predicate = " AND CAST(" + field + " AS BINARY)=CAST(%s AS BINARY)"
                params = [ref]
        else:
            ids = [fields.get("student_id")] if op == "profile" else fields.get("student_ids")
            if (not isinstance(ids, list) or not ids or len(ids) > 20 or not all(isinstance(i, str) for i in ids)
                    or len(ids) != len(set(ids)) or not set(ids).issubset(keys)):
                return 403, {}
        if not ids:
            return 200, {"student_ids": []}
        if op == "roster":
            extra = ",p.col_name,''" if fields.get("names_only") is True else LABEL
            if fields.get("include_number") is True:
                extra += ",s.col_personal_id"
            if fields.get("include_profile") is True:
                if len(ids) != 1:
                    return 403, {}
                extra += PROFILE
        elif op == "profile":
            columns = {"class_name": ",COALESCE(s.col_class,'')", "major": ",COALESCE(s.col_major,'')"}
            view = fields.get("view")
            requested = ("class_name", "major") if view == "class_major" else (view,)
            if not isinstance(view, str) or not all(key in columns for key in requested):
                return 403, {}
            extra = "".join(columns[key] for key in requested)
        rows = self._select(KEYS + extra + BOUND + " AND s.col_id IN %s" + predicate +
                            " ORDER BY s.col_id LIMIT 21",
                            (grant.teacher_id, grant.teacher_ref, tuple(keys[i] for i in ids), *params))
        # Verify the person/number binding and the authorization again after I/O.
        current = self._current(actor)
        if not current or current != grant:
            return 403, {}
        matched = {row[1]: row for row in rows if row[1] in ids and keys[row[1]] == row[0]}
        if len(matched) != len(rows):
            return 403, {}
        if op in {"visibility", "resolve"}:
            if op == "resolve" and len(matched) > 1:
                return 409, {}
            return 200, {"student_ids": list(matched)}
        if set(ids) != matched.keys():
            return 403, {}
        if op == "profile":
            _, sid, *values = rows[0]
            return 200, {"student_id": sid, **dict(zip(requested, values, strict=True))}
        result = []
        for _, sid, name, group, *rest in rows:
            item = dict(student_id=sid, name=name, class_name=group)
            if fields.get("include_number") is True:
                item["student_number"] = rest.pop(0)
            if fields.get("include_profile") is True:
                item["major"], item["college"] = rest
            result.append(item)
        return 200, result
