"""One-way directory import. Source IDs never grant access."""

import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import uuid4

from .application import Application
from .mysql import DataSource, read_only


@dataclass(frozen=True, repr=False)
class Student:
    row_id: int
    person: int | None
    number: str
    linked_number: str
    name: str
    enrolled: int | None
    group: str = ""
    major: str = ""
    college: str = ""
    instructor: str = ""
    linked: bool = True


@dataclass(frozen=True, repr=False)
class Teacher:
    person: int
    number: str
    name: str


@dataclass(frozen=True)
class Report:
    total: int
    accepted: int
    rejected: dict[str, int]
    candidates: dict[str, int]


# READ COMMITTED uses a new snapshot per statement. Use a single, read-only
# statement for both populations; never change the source isolation level.
SOURCE_CHECK = """SELECT DATABASE(),@@transaction_isolation,COUNT(*) FROM information_schema.tables
    WHERE table_schema=DATABASE() AND engine='InnoDB' AND table_name IN
    ('user_tbl_student_info','user_tbl_personal_info','user_tbl_teacher_info')"""
DIRECTORY_SELECT = """SELECT 's',s.col_id,s.col_person_id,s.col_personal_id,p.col_personal_id,
    p.col_name,s.col_in_school,s.col_class,s.col_major,s.col_college,s.col_instructor,p.col_id
    FROM user_tbl_student_info s LEFT JOIN user_tbl_personal_info p ON s.col_person_id=p.col_id
    UNION ALL
    SELECT 't',NULL,t.col_person_id,NULL,p.col_personal_id,p.col_name,NULL,NULL,NULL,NULL,NULL,p.col_id
    FROM user_tbl_teacher_info t JOIN user_tbl_personal_info p ON p.col_id=t.col_person_id"""


def read_directory(source: DataSource) -> tuple[list[Student], list[Teacher]]:
    """Fixed SELECT list. This code has no target connection or write method."""
    if source.database != "yiban":
        raise ValueError("来源库须为 yiban")
    students, teachers = [], []
    with read_only(source) as cur:
        cur.execute(SOURCE_CHECK)
        name, isolation, count = cur.fetchone()
        if name != "yiban" or isolation not in {"REPEATABLE-READ", "READ-COMMITTED"} or count != 3:
            raise ValueError("来源库、隔离级别或表引擎不支持一致性读取")
        cur.execute(DIRECTORY_SELECT)
        for row in cur:
            if row[0] == "s":
                students.append(Student(*row[1:-1], linked=row[-1] is not None))
            elif row[0] == "t":
                teachers.append(Teacher(row[2], row[4], row[5]))
            else:
                raise ValueError("未识别的来源记录")
    return students, teachers


def _clean(value):
    return (value or "").strip()


def _reason(s, numbers, people):
    if type(s.person) is not int or s.person <= 0:
        return "missing_person"
    if not s.linked:
        return "orphan_person"
    if not s.number or s.number != s.linked_number:
        return "identity_conflict"
    if s.enrolled != 1:
        return "not_confirmed_enrolled"
    if not re.fullmatch(r"[0-9]{10}", s.number):
        return "invalid_number"
    if people[s.person] != 1 or numbers[s.number] != 1:
        return "duplicate_identity"
    if not _clean(s.name) or any(
        len(_clean(x)) > size for x, size in ((s.name, 128), (s.group, 48), (s.major, 128), (s.college, 128))
    ):
        return "invalid_profile"
    return None


def classify(students, teachers):
    if any(type(s.row_id) is not int or s.row_id <= 0 for s in students) or len(
        {s.row_id for s in students}
    ) != len(students):
        raise ValueError("来源记录键无效或重复")
    by_name, by_number = defaultdict(set), defaultdict(set)
    for t in teachers:
        if type(t.person) is int and t.person > 0:
            by_name[_clean(t.name)].add(t.person)
            by_number[_clean(t.number)].add(t.person)
    people = Counter(s.person for s in students)
    numbers = Counter(s.number for s in students)
    issues, accepted = {}, []
    for row in students:
        reason = _reason(row, numbers, people)
        if reason:
            issues[row.row_id] = reason
            continue
        label = _clean(row.instructor)
        numeric = bool(re.fullmatch(r"[0-9]+", label))
        matches = (by_number if numeric else by_name).get(label, set()) if label else set()
        if len(matches) == 1:
            kind = "number" if numeric else "name"
        elif matches:
            kind = "ambiguous"
        else:
            kind = "unmatched" if label else "empty"
        accepted.append((row, kind, next(iter(matches)) if len(matches) == 1 else None))
    return accepted, issues


def _report(accepted, issues):
    return Report(
        len(accepted) + len(issues),
        len(accepted),
        dict(Counter(issues.values())),
        dict(Counter(kind for _, kind, _ in accepted)),
    )


def preview(students, teachers):
    return _report(*classify(students, teachers))


def publish(
    app: Application,
    students: list[Student],
    teachers: list[Teacher],
    *,
    batch: str,
    cutoff: datetime,
    expires: datetime,
    expected: int,
    expected_issues: dict[str, int],
    source_code: str,
) -> Report:
    """Publish a complete reconciled roster. Caller supplies the approved control totals."""
    if source_code != ("synthetic" if app.synthetic else "yiban"):
        raise ValueError("数据来源与目标环境不一致")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", batch) or cutoff.microsecond or expires.microsecond:
        raise ValueError("批次号或时间精度错误")
    if cutoff.tzinfo or expires.tzinfo or cutoff >= expires:
        raise ValueError("使用北京时间，截止时间必须早于失效时间")
    students = sorted(students, key=lambda r: r.row_id)
    accepted, issues = classify(students, teachers)
    report = _report(accepted, issues)
    if not accepted or expected != len(students) or expected_issues != report.rejected:
        raise ValueError("批次对账不符，未发布")
    fingerprint = hashlib.sha256()
    for entry in [source_code, cutoff.isoformat(), expires.isoformat()]:
        fingerprint.update((entry + "\n").encode())
    for entry in [*students, *sorted(teachers, key=lambda r: (r.person, r.number or "", r.name or ""))]:
        fingerprint.update(json.dumps(asdict(entry), sort_keys=True).encode())
    digest = fingerprint.hexdigest()
    with app.transaction(write=True) as cur:
        cur.execute("SELECT batch_id FROM data_publish_version WHERE domain='directory' FOR UPDATE")
        version = cur.fetchone()
        if not version:
            raise ValueError("缺少发布指针")
        cur.execute("SELECT digest FROM school_import_batch WHERE batch_id=%s", (batch,))
        prior = cur.fetchone()
        if prior:
            if prior["digest"] != digest:
                raise ValueError("批次号已被不同内容使用")
            return report
        cur.execute("SELECT NOW(3) AS stamp,MAX(source_cutoff) AS latest FROM school_import_batch")
        clock = cur.fetchone()
        if not (cutoff <= clock["stamp"] < expires) or (clock["latest"] and cutoff <= clock["latest"]):
            raise ValueError("批次过期、回退或尚未生效")
        cur.execute(
            "SELECT source_id,person_id,student_number,student_id FROM source_identity_mapping "
            "WHERE source_code=%s",
            (source_code,),
        )
        existing = {r["source_id"]: r for r in cur.fetchall()}
        identities, enrollment, candidates = [], [], []
        for s, kind, teacher in accepted:
            old = existing.get(s.row_id)
            if old and (old["person_id"] != s.person or old["student_number"] != s.number):
                raise ValueError("来源键被复用，需重新核验身份")
            sid = old["student_id"] if old else uuid4().hex
            if not old:
                identities.append((source_code, s.row_id, s.person, s.number, sid))
            enrollment.append(
                (
                    sid,
                    cutoff,
                    _clean(s.name),
                    _clean(s.group) or None,
                    _clean(s.major) or None,
                    _clean(s.college) or None,
                )
            )
            candidates.append((batch, sid, cutoff, kind, teacher))
        cur.execute(
            "INSERT INTO school_import_batch (batch_id,source_code,source_cutoff,expires_at,"
            "input_count,accepted_count,rejected_count,digest) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (batch, source_code, cutoff, expires, expected, len(accepted), len(issues), digest),
        )
        if identities:
            cur.executemany(
                "INSERT INTO school_student(student_id) VALUES (%s)", [(r[-1],) for r in identities]
            )
            cur.executemany("INSERT INTO source_identity_mapping VALUES (%s,%s,%s,%s,%s)", identities)
        cur.executemany(
            "INSERT INTO student_enrollment (student_id,effective_from,student_name,class_name,"
            "major_name,college_name) VALUES (%s,%s,%s,%s,%s,%s)",
            enrollment,
        )
        cur.executemany("INSERT INTO counselor_assignment_candidate VALUES (%s,%s,%s,%s,%s)", candidates)
        if issues:
            cur.executemany(
                "INSERT INTO data_quality_issue VALUES (%s,%s,%s)", [(batch, k, v) for k, v in issues.items()]
            )
        cur.execute("UPDATE data_publish_version SET batch_id=%s WHERE domain='directory'", (batch,))
    return report


@dataclass(frozen=True, repr=False)
class Grant:
    source_id: int
    resource: str
    starts: datetime
    ends: datetime


def replace_grants(app, *, actor, batch, reference, expected_revision, grants: list[Grant]):
    """Apply an independently approved, complete list for ONE actor. An empty list revokes access."""
    allowed = {"student.directory", "academic.summary", "contact.read", "profile.support"}
    if type(expected_revision) is not int or not actor or actor.strip() != actor:
        raise ValueError("主体标识或授权版本无效")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", reference):
        raise ValueError("需提供有效的审批引用")
    pairs = {(g.source_id, g.resource) for g in grants}
    if len(pairs) != len(grants) or any(
        type(g.source_id) is not int
        or g.resource not in allowed
        or g.starts.tzinfo
        or g.ends.tzinfo
        or g.starts >= g.ends
        or (g.source_id, "student.directory") not in pairs
        for g in grants
    ):
        raise ValueError("核准清册有重复、无效资源、时间或缺少基础范围")
    with app.transaction(write=True) as cur:
        cur.execute("SELECT batch_id FROM data_publish_version WHERE domain='directory' FOR UPDATE")
        current = cur.fetchone()
        if not current or current["batch_id"] != batch:
            raise ValueError("清册与当前目录版本不符")
        cur.execute(
            "SELECT revision FROM app_actor WHERE actor_id=%s AND actor_kind='staff' FOR UPDATE", (actor,)
        )
        person = cur.fetchone()
        if not person or person["revision"] != expected_revision:
            raise ValueError("未找到主体或授权版本已变化")
        approved = []
        if grants:
            cur.execute(
                """SELECT p.resource_code FROM app_actor a JOIN actor_role r ON a.actor_id=r.actor_id
                JOIN access_policy p ON p.role_id=r.role_id WHERE a.actor_id=%s AND a.enabled=1
                AND r.role_id='counselor' AND p.operation='select'""",
                (actor,),
            )
            if not {g.resource for g in grants} <= {r["resource_code"] for r in cur.fetchall()}:
                raise ValueError("岗位权限未覆盖清册")
            cur.execute(
                """SELECT i.source_id,i.student_id FROM source_identity_mapping i
                JOIN counselor_assignment_candidate m ON m.student_id=i.student_id
                JOIN school_import_batch b ON b.batch_id=m.batch_id AND b.source_code=i.source_code
                WHERE m.batch_id=%s AND b.expires_at>NOW(3) AND i.source_id IN %s""",
                (batch, tuple({g.source_id for g in grants})),
            )
            ids = {r["source_id"]: r["student_id"] for r in cur.fetchall()}
            if any(g.source_id not in ids for g in grants):
                raise ValueError("目录中不存在有效学生")
            approved = [
                (
                    actor,
                    ids[g.source_id],
                    g.resource,
                    g.starts,
                    g.ends,
                    reference,
                    batch,
                    expected_revision + 1,
                )
                for g in grants
            ]
        cur.execute(
            """UPDATE student_access_scope SET revoked_at=NOW(3) WHERE actor_id=%s
                       AND directory_batch IS NOT NULL AND revoked_at IS NULL""",
            (actor,),
        )
        if approved:
            cur.executemany(
                """INSERT INTO student_access_scope
                (actor_id,student_id,resource_code,valid_from,valid_until,grant_ref,directory_batch,grant_revision)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                approved,
            )
        cur.execute("UPDATE app_actor SET revision=revision+1 WHERE actor_id=%s", (actor,))
        cur.execute(
            """INSERT INTO data_access_audit(request_id,actor_id,service_code,operation,resource_code,
                    decision,target_ref,data_version) VALUES (%s,%s,'grant_admin','replace','student.access',
                    'allowed',%s,%s)""",
            (uuid4().hex, actor, reference, batch),
        )
