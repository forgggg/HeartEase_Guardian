from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date

import pytest
from sqlalchemy import create_engine

from .demo import DEMO, memory_engine, sample
from .metrics import Publication, aggregate

TERM = "2026-2"
PASS = "course_pass_rate"
WARN = "academic_warning_rate"
PUB = Publication("mock", "fixture-1", date(2026, 11, 16), 5, ("academic", "v1"))


@pytest.fixture
def db():
    engine = memory_engine(("a", "b", "c", "d", "e", "f"))
    try:
        yield engine
    finally:
        engine.dispose()


def run(db, key=PASS, context=DEMO, pub=PUB):
    return aggregate(db, {"metric_id": key, "terms": [TERM]}, context, pub)


def courses(db, values):
    with db.begin() as conn:
        conn.exec_driver_sql("INSERT INTO school_course_result VALUES (?, ?, ?, ?, NULL, ?)", [
            (student, TERM, str(i), passed, "2026-11-16")
            for i, (student, passed) in enumerate(values)
        ])


def test_project_workbooks():
    db, pub = sample()
    try:
        request = {"metric_id": "course_mean_score", "terms": [TERM, "2026-1", TERM]}
        result = aggregate(db, request, DEMO, pub)
        assert result["source_type"] == "mock"
        assert [(g["value"], g["denominator"]) for g in result["groups"]] == [(93.09, 160), (87.71, 160)]
        assert run(db, pub=pub)["groups"][0]["value"] == 100
        result = aggregate(db, dict(request, metric_id="attendance_coverage"), DEMO, pub)
        assert result["empty_terms"] == ["2026-1"]
        assert [(g["numerator"], g["denominator"], g["value"]) for g in result["groups"]] == [(6, 20, 30)]
    finally:
        db.dispose()


def test_scope_precedes_aggregation_and_no_join_multiplication(db):
    courses(db, zip("abcdefx", (1, 1, 1, 0, 0, None, 1)))
    with db.begin() as conn:
        conn.exec_driver_sql("INSERT INTO actor_role VALUES ('demo_reader', 'second')")
        conn.exec_driver_sql("INSERT INTO access_policy SELECT 'second', resource_code, operation FROM access_policy")
        conn.exec_driver_sql("INSERT INTO student_access_scope SELECT actor_id, resource_code, student_id, '2020-01-01', NULL, NULL FROM student_access_scope")
        conn.exec_driver_sql("INSERT INTO school_course_result VALUES ('a','2026-2','future',1,75,'2026-11-17')")
    result = run(db)
    assert result["groups"] == [{"dimensions": {"term": TERM}, "status": "ok", "value": 60,
                                  "numerator": 3, "denominator": 5, "unknown_count": 1}]
    with db.begin() as conn:
        conn.exec_driver_sql("UPDATE student_access_scope SET revoked_at = '2020-01-01' WHERE student_id = 'a'")
    assert run(db)["groups"] == [{"dimensions": {"term": TERM}, "status": "suppressed"}]


def test_repeat_warning_is_one_student_and_only_current_rule_counts(db):
    with db.begin() as conn:
        conn.exec_driver_sql("""
            INSERT INTO warning_record VALUES (?, '2026-2', ?, ?, 'academic_risk', 'academic', ?)
        """, [
            (student, status, "2026-11-16 23:59:59", "v1")
            for student, status in zip("aaabbcdef", ("hit", "hit", "miss", "miss", "hit", "miss", "miss", "miss", "insufficient_data"))
        ] + [("d", "hit", "2026-11-17", "v1"), ("e", "hit", "2026-11-15", "old")])
    g, = run(db, WARN)["groups"]
    assert (g["numerator"], g["denominator"], g["unknown_count"], g["value"]) == (2, 5, 1, 40)
    assert run(db, WARN, pub=replace(PUB, warning_ruleset=None)) == {"status": "unavailable"}


def test_empty_unavailable_unknown_and_true_zero_are_distinct(db):
    assert run(db)["groups"] == [] and run(db)["empty_terms"] == [TERM]
    assert run(create_engine("sqlite://")) == {"status": "unavailable"}
    courses(db, [(s, None) for s in "abcde"])
    group, = run(db)["groups"]
    assert group["value"] is None and group["status"] == "unknown" and group["unknown_count"] == 5
    with db.begin() as conn:
        conn.exec_driver_sql("UPDATE school_course_result SET passed = 0")
    assert run(db)["groups"][0]["value"] == 0


def test_many_courses_from_one_student_still_suppressed(db):
    courses(db, [("a", 1)] * 10)
    assert run(db)["groups"] == [{"dimensions": {"term": TERM}, "status": "suppressed"}]


def test_worker_reads_the_same_demo_database(db):
    courses(db, [(s, 1) for s in "abcde"])
    with ThreadPoolExecutor(max_workers=1) as pool:
        group, = pool.submit(run, db).result()["groups"]
    assert group["value"] == 100


@pytest.mark.parametrize("change", [
    "UPDATE app_actor SET enabled=0",
    "UPDATE student_access_scope SET valid_until='2020-01-01'",
    "UPDATE student_access_scope SET valid_from='2099-01-01'",
    "UPDATE student_access_scope SET revoked_at='2020-01-01'",
    "UPDATE access_policy SET operation='update'",
    "UPDATE actor_role SET role_id='unassigned'",
])
def test_default_deny(db, change):
    with db.begin() as conn:
        conn.exec_driver_sql(change)
    assert run(db) == {"status": "denied"}


def test_caller_controls_neither_scope_nor_sql(db):
    assert run(db, context=replace(DEMO, allowed_metrics=frozenset())) == {"status": "denied"}
    for overrides in ({"terms": []}, {"terms": ["2026-9"]}, {"metric_id": "unregistered"},
                      {"actor_id": "x"}, {"sql": "SELECT 1"}, {"min_students": 1}):
        request = {"metric_id": PASS, "terms": [TERM], **overrides}
        assert aggregate(db, request, DEMO, PUB) == {"status": "invalid_request"}
