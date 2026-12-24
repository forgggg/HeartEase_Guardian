"""仓库根目录执行 python -m Backend.data_engine.demo。只读样例，数据库仅存在于内存。"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import create_engine, text
from sqlalchemy.pool import QueuePool

from .metrics import METRICS, Context, Publication, aggregate

DATA = Path(__file__).resolve().parents[2] / "data" / "academic"
DEMO = Context("demo_reader", "demo-academic", frozenset(METRICS))

# 只建演示查询涉及的列。正式表和约束见 docs/database/003、004。
_SCHEMA = (
    "app_actor(actor_id TEXT PRIMARY KEY, enabled INTEGER)",
    "actor_role(actor_id TEXT, role_id TEXT)",
    "access_policy(role_id TEXT, resource_code TEXT, operation TEXT)",
    "student_access_scope(actor_id TEXT, resource_code TEXT, student_id TEXT, valid_from TEXT, valid_until TEXT, revoked_at TEXT)",
    "school_course_result(student_id TEXT, term TEXT, course_id TEXT, passed INTEGER, score NUMERIC, data_as_of TEXT, PRIMARY KEY(student_id, term, course_id))",
    "academic_term_fact(student_id TEXT, term TEXT, data_as_of TEXT, PRIMARY KEY(student_id, term))",
    "school_attendance(student_id TEXT, term TEXT, course_id TEXT, PRIMARY KEY(student_id, term, course_id))",
    "warning_record(student_id TEXT, term TEXT, status TEXT, created_at TEXT, warning_type TEXT, ruleset_id TEXT, ruleset_version TEXT)",
)


def memory_engine(students):
    # 工作线程与主线程轮流使用同一条连接，否则各自会看到不同的内存库。
    db = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
    )
    with db.begin() as conn:
        for schema in _SCHEMA:
            conn.exec_driver_sql("CREATE TABLE " + schema)
        conn.exec_driver_sql("INSERT INTO app_actor VALUES ('demo_reader', 1)")
        conn.exec_driver_sql("INSERT INTO actor_role VALUES ('demo_reader', 'demo')")
        for key in METRICS:
            resource = "analytics." + key
            conn.exec_driver_sql("INSERT INTO access_policy VALUES ('demo', ?, 'select')", (resource,))
            conn.exec_driver_sql(
                "INSERT INTO student_access_scope VALUES ('demo_reader', ?, ?, '2000-01-01', NULL, NULL)",
                [(resource, student) for student in students],
            )
    return db


def _read(name, fields):
    book = load_workbook(DATA / f"{name}.xlsx", read_only=True, data_only=True)
    try:
        rows = book.active.values
        header = next(rows)
        columns = {f: header.index(f) for f in fields.split()}
        return [{key: row[index] for key, index in columns.items()} for row in rows]
    finally:
        book.close()


def sample():
    # 显式选择模拟样例，不加载学生姓名、联系方式或谈话记录。
    meta, = _read("batch_metadata", "version data_as_of students")
    summary = _read("academic_summary", "student_id term data_as_of")
    results = _read("course_results", "student_id term course_id passed score data_as_of")
    attendance = _read("attendance", "student_id term course_id")
    students = {row["student_id"] for row in summary}
    if len(students) != int(meta["students"]) or any(
        r["student_id"] not in students for r in results + attendance
    ):
        raise ValueError("样例学号范围与清单不一致")
    if any(r["data_as_of"] != meta["data_as_of"] for r in results + summary):
        raise ValueError("样例数据截止日不一致")
    db = memory_engine(students)
    with db.begin() as conn:
        conn.execute(text("INSERT INTO academic_term_fact VALUES (:student_id,:term,:data_as_of)"), summary)
        conn.execute(text("""
            INSERT INTO school_course_result VALUES
            (:student_id,:term,:course_id,:passed,:score,:data_as_of)
        """), results)
        conn.execute(text("INSERT INTO school_attendance VALUES (:student_id,:term,:course_id)"), attendance)
    publication = Publication("mock", f"academic-{meta['version']}", date.fromisoformat(meta["data_as_of"]), 5)
    return db, publication


def main():
    db, pub = sample()
    try:
        for key in ("course_pass_rate", "course_mean_score", "attendance_coverage"):
            result = aggregate(db, {"metric_id": key, "terms": ["2026-1", "2026-2"]}, DEMO, pub)
            print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        db.dispose()


if __name__ == "__main__":
    main()
