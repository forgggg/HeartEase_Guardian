"""Default tests need no credentials. Integration cases use a disposable socket-only instance."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from Backend.changfeng.tests.test_chat import events
from Backend.common.config import Settings
from Backend.common.main import create_app
from Backend.common.model_policy import model_text
from Backend.common.models import ApprovedReply, PublishedTurn, SendMessage
from Backend.common.session_memory import AnalysisScope
from Backend.common.store import MessageConflict, SessionBusy, SessionNotFound
from Backend.common.tests.test_identity import login, session
from Backend.common.tests.test_intent_dispatch_v2 import contact_model
from Backend.database.application import Application, ConfigurationError
from Backend.database.chat import MySQLChatStore
from Backend.database.directory import DatabaseIdentity, Directory
from Backend.database.mysql import DataSource
from Backend.database.sync import (
    Grant,
    Student,
    Teacher,
    preview,
    publish,
    replace_grants,
)
from Backend.intent.models import SessionQuery, SynthesisQuery
from Backend.xh.app.data.mysql_source import MySQLAcademicDataSource

STUDENTS = [
    Student(i, i + 100, f"{i:010}", f"{i:010}", name, 1, "测试一班", "测试专业", "测试学院", label)
    for i, (name, label) in enumerate(
        [("林星河", "001"), ("陈小川", "周老师"), ("陈小川", ""), ("苏清舟", "009")], 1
    )
]
TEACHERS = [Teacher(21, "001", "周老师"), Teacher(22, "002", "周老师")]


def test_reject_mixed_environments_and_unsafe_identifiers():
    for target, synthetic in [
        ("yiban", False),
        ("yiban", True),
        ("changfeng", True),
        ("changfeng_test", False),
    ]:
        with pytest.raises(ConfigurationError):
            Application(DataSource("localhost", 3306, target, "x", "x"), synthetic=synthetic)
    with pytest.raises(ValueError):
        create_app(Settings(_env_file=None, data_source="mysql", env="prod", auth_mode="mock"))
    assert model_text("2025-2026 学年 0000000001") == "2025-2026 学年 【编号已隐藏】"


def test_quality_and_collision_rules():
    s = STUDENTS[0]
    result = preview(
        STUDENTS
        + [
            replace(s, row_id=8, person=None, number=""),
            replace(s, row_id=9, person=70, number="x", linked=False),
            replace(s, row_id=10, person=50, number="y"),
            replace(s, row_id=11, person=60, number="z", linked_number="z", enrolled=None),
        ],
        TEACHERS,
    )
    assert result.candidates == {"number": 1, "ambiguous": 1, "empty": 1, "unmatched": 1}
    assert result.rejected == {
        "missing_person": 1,
        "orphan_person": 1,
        "identity_conflict": 1,
        "not_confirmed_enrolled": 1,
    }
    dup = preview([s, replace(s, row_id=9, person=50)], [])
    assert dup.rejected == {"duplicate_identity": 2}


@pytest.fixture(scope="module")
def appdb():
    socket = os.getenv("CF_DISPOSABLE_MYSQL_SOCKET")
    if not socket:
        pytest.skip("requires the disposable MySQL test instance")
    app = Application(
        DataSource("localhost", 3306, "changfeng_test", "root", ""), synthetic=True, socket=socket
    )
    app.check_schema()
    with app.transaction() as cur:
        cur.execute("SELECT @@skip_networking AS isolated, NOW() AS stamp")
        info = cur.fetchone()
        assert info["isolated"]
        cur.execute("SELECT COUNT(*) AS n FROM app_actor")
        assert cur.fetchone()["n"] == 0, "Use an empty disposable test instance"
    clock = info["stamp"]
    params = dict(
        batch="first",
        source_code="synthetic",
        cutoff=clock - timedelta(hours=1),
        expires=clock + timedelta(hours=1),
        expected=4,
        expected_issues={},
    )
    a = publish(app, STUDENTS, TEACHERS, **params)
    assert publish(app, STUDENTS, TEACHERS, **params) == a
    with pytest.raises(ValueError):
        publish(app, STUDENTS[:3], TEACHERS, **params)
    with app.transaction(write=True) as cur:
        cur.execute("INSERT INTO access_role VALUES ('counselor','辅导员')")
        for key in ("student.directory", "academic.summary", "contact.read"):
            cur.execute("INSERT INTO access_policy VALUES ('counselor',%s,'select')", (key,))
        for user in ("test-a", "test-b", "test-c"):
            cur.execute(
                "INSERT INTO app_actor(actor_id,display_name,actor_kind) VALUES (%s,'测试老师','staff')",
                (user,),
            )
            cur.execute("INSERT INTO actor_role VALUES (%s,'counselor')", (user,))
    assert not DatabaseIdentity(app).lookup("test-a").student_scope
    app.batch = params
    return app


def assign(app, actor, revision, rows):
    grants = [
        Grant(i, key, app.batch["cutoff"], app.batch["expires"])
        for i in rows
        for key in ("student.directory", "academic.summary", "contact.read")
    ]
    replace_grants(
        app, actor=actor, batch="first", reference="test", expected_revision=revision, grants=grants
    )


def test_mysql_session_and_receipts(appdb):
    store = MySQLChatStore(appdb)
    store.initialize()
    owner = "test-b"
    sid = store.create_session(owner)
    msg = SendMessage(message="您好", client_message_id="t" * 128)
    with ThreadPoolExecutor(max_workers=5) as pool:
        reserved = list(pool.map(lambda _: store.reserve(owner, sid, msg, 15), range(5)))
    assert sum(is_new for _, is_new in reserved) == 1
    assert len({t.request_id for t, _ in reserved}) == 1
    first = reserved[0][0]
    with pytest.raises(SessionNotFound):
        store.snapshot("test-a", sid)
    with pytest.raises(SessionBusy):
        store.reserve(owner, sid, msg.model_copy(update={"client_message_id": "other"}), 5)
    with pytest.raises(MessageConflict):
        store.reserve(owner, sid, msg.model_copy(update={"message": "其他问题"}), 5)
    result = PublishedTurn(
        status="answered", approved_message="您好", reply=ApprovedReply(message_id="r", text="您好")
    )
    store.finish(first, result)
    later, _ = store.reserve(owner, sid, msg.model_copy(update={"client_message_id": "two"}), 15)
    store.finish(
        later, result.model_copy(update={"memory_kind": "history", "memory_sources": [first.request_id]})
    )
    store.finish(first, PublishedTurn(status="denied"))
    assert store.get_turn(first.request_id).result.status == "answered"
    assert len(store.sources(owner, later.request_id, [first.request_id])) == 1
    store.redact_revoked(owner, first)
    assert [t.result.status for t in store.snapshot(owner, sid).history] == ["denied", "denied"]
    late, _ = store.reserve(owner, sid, msg.model_copy(update={"client_message_id": "late"}), -1)
    store.finish(late, result)
    assert store.get_turn(late.request_id).result.status == "unavailable"
    event = store.sync_receipts(owner, {"f"}, None)["f"][0]
    assert store.sync_receipts(owner, {"f"}, event)["f"] == (event, True)
    assert store.sync_receipts("test-a", {"f"}, event)["f"][1] is False


def test_mysql_chat(appdb, monkeypatch):
    assign(appdb, "test-a", 1, [1, 2, 3])
    assign(appdb, "test-b", 1, [4])
    sid = next(iter(DatabaseIdentity(appdb).lookup("test-b").student_scope))
    (
        status,
        data,
    ) = Directory(appdb).read("test-a", "career", "roster", uuid4().hex, student_ids=[sid])
    assert status == 403 and not data
    cfg = Settings(
        _env_file=None,
        env="dev",
        auth_mode="mock",
        data_source="mysql",
        intent_preview=True,
        mysql_test_tokens={"test-a": "first", "test-b": "second"},
        dev_tokens={"test-a": "legacy"},
    )
    monkeypatch.setattr(Application, "load", lambda *a, **kw: appdb)
    model = contact_model()
    with TestClient(create_app(cfg, intent_model=model)) as client:
        assert client.get("/health/ready").status_code == 200
        assert client.post("/v1/auth/login", headers={"Authorization": "Bearer legacy"}).status_code == 401
        headers, other = login(client), login(client, "second")
        path = session(client, headers)
        assert client.get(path, headers=other).status_code == 404

        def ask(text):
            frames = events(
                client.post(path, headers=headers, json={"client_message_id": uuid4().hex, "message": text})
            )
            assert frames[-1][0] == "done"
            return frames[-1][1]

        roster = ask("我都带哪些学生")
        assert "林星河" in str(roster) and "苏清舟" not in str(roster) and "0000000001" not in str(roster), (
            roster
        )
        numbers = ask("他们的学号呢")
        assert "0000000001" in str(numbers) and "0000000004" not in str(numbers), numbers
        email = ask("那他们的邮箱呢")
        assert (
            email["status"] == "no_evidence" and "暂无可核验" in str(email) and "0000000001" not in str(email)
        ), email
        assert "0000000001" not in str(model.await_args_list)
        assert ask("查询陈小川的个人信息")["status"] == "needs_info"
        selected = ask("0000000002")
        assert "0000000002" in str(selected) and "0000000003" not in str(selected), selected
        assert ask("查询学号0000000004的个人信息")["status"] == "no_evidence"
        assert ask("查询林星河的个人信息")["status"] == "answered"
        recap = ask("我刚刚都问了你哪些问题")
        assert "所带学生名单" in str(recap) and "0000000001" not in str(recap), recap
        with appdb.transaction() as cur:
            for table, col in [
                ("chat_turn", "result_json"),
                ("chat_session", "state_json"),
                ("chat_task", "digest"),
            ]:
                cur.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE {col} LIKE '%%0000000001%%'")
                assert not cur.fetchone()["n"]
                cur.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE {col} LIKE '%%0000000002%%'")
                assert not cur.fetchone()["n"]
        store = MySQLChatStore(appdb)
        current, _ = store.reserve(
            "test-a", path.split("/")[-2], SendMessage(message="回顾", client_message_id="index"), 10
        )
        for query in (
            SessionQuery(operation="summary"),
            SessionQuery(operation="subjects"),
            SessionQuery(operation="question", turn=-1),
        ):
            assert store.memory_entries("test-a", current, query, 10)
        assert not store.memory_entries(
            "test-a", current, AnalysisScope(SynthesisQuery(purpose="advice"), None, {}), 10
        )
        assert store.recover_task("test-a", current, "absent", "absent") is None
        store.finish(current, PublishedTurn(status="unavailable"))
        assign(appdb, "test-a", 2, [])
        assert client.get(path, headers=headers).status_code == 401
        history = client.get(path, headers=login(client))
        assert (
            history.status_code == 200 and "林星河" not in history.text and "0000000001" not in history.text
        )


def test_academic_summary_and_expiry(appdb):
    assign(appdb, "test-c", 1, [1])
    identity = DatabaseIdentity(appdb)
    (sid,) = identity.lookup("test-c").student_scope
    source = MySQLAcademicDataSource(Directory(appdb), "test-c")
    assert source.is_available()
    assert source.resolve_student("林星河").candidates[0].student_id == sid
    assert not source.is_authorized("test-b", sid)
    with appdb.transaction(write=True) as cur:
        cur.execute("""INSERT INTO academic_term VALUES
            ('old',CURRENT_DATE-INTERVAL 200 DAY,CURRENT_DATE-INTERVAL 100 DAY,'旧学期'),
            ('now',CURRENT_DATE-INTERVAL 50 DAY,CURRENT_DATE+INTERVAL 50 DAY,'本学期')""")
        cur.execute(
            "INSERT INTO academic_term_fact(student_id,term,average_score,data_as_of) "
            "VALUES (%s,'old',83,CURRENT_DATE)",
            (sid,),
        )
    assert source.overview(sid, "current")[0] == 404
    assert source.overview(sid, "previous")[1]["requested_term"] == "old"
    assert source.get_facts(sid, "now") is None
    assert source.get_latest_facts(sid).academic_summary["average_score"] == 83
    assert source.get_facts(sid, "old").academic_summary["gpa"] is None
    store = MySQLChatStore(appdb, retention_seconds=60)
    chat = store.create_session("test-c")
    turn, _ = store.reserve("test-c", chat, SendMessage(message="成绩", client_message_id="term"), 20)
    store.finish(
        turn,
        PublishedTurn(
            status="answered",
            approved_message="成绩",
            reply=ApprovedReply(message_id="term", text="已核验"),
            protected_subject_refs=["xh:" + sid],
        ),
    )
    with appdb.transaction(write=True) as cur:
        cur.execute(
            "UPDATE chat_turn SET published_at=NOW()-INTERVAL 1 HOUR WHERE request_id=%s", (turn.request_id,)
        )
    store.purge_expired()
    assert store.get_turn(turn.request_id).result.status == "denied"
    with pytest.raises(ValueError):
        assign(appdb, "test-c", 2, [99])
    assert identity.lookup("test-c").allows_student(sid)
    assign(appdb, "test-c", 2, [4])
    with pytest.raises(PermissionError):
        source.get_facts(sid, "old")
    with pytest.raises(ValueError):
        assign(appdb, "test-c", 2, [1])


def test_batch_switch_and_rollback(appdb):
    from contextlib import contextmanager

    from Backend.database.application import DatabaseUnavailable

    class Abort(Exception):
        pass

    # Exercise a new version inside an outer transaction, then simulate interruption.
    with pytest.raises(Abort), appdb.transaction(write=True) as cur:

        class Staged:
            synthetic = True

            @contextmanager
            def transaction(self, **kwargs):
                yield cur

        app = Staged()
        old = appdb.batch
        next_batch = dict(old, batch="second", cutoff=old["cutoff"] + timedelta(seconds=5))
        with pytest.raises(ValueError):
            publish(app, [replace(STUDENTS[0], person=400), *STUDENTS[1:]], TEACHERS, **next_batch)
        student = replace(STUDENTS[0], row_id=100, person=None, number="")
        publish(
            app,
            [*STUDENTS, student],
            TEACHERS,
            **dict(next_batch, expected=5, expected_issues={"missing_person": 1}),
        )
        cur.execute("SELECT COUNT(*) AS n FROM data_quality_issue WHERE batch_id='second'")
        assert cur.fetchone()["n"] == 1
        cur.execute("SELECT COUNT(*) AS n FROM source_identity_mapping")
        assert cur.fetchone()["n"] == 4
        assert not DatabaseIdentity(app).lookup("test-b").student_scope
        cur.execute(
            "UPDATE school_import_batch SET expires_at=NOW()-INTERVAL 1 MINUTE WHERE batch_id='second'"
        )
        with pytest.raises(DatabaseUnavailable):
            DatabaseIdentity(app).lookup("test-b")
        raise Abort
    with appdb.transaction() as cur:
        cur.execute("SELECT batch_id FROM data_publish_version WHERE domain='directory'")
        assert cur.fetchone()["batch_id"] == "first"
        cur.execute("SELECT COUNT(*) AS n FROM school_import_batch")
        assert cur.fetchone()["n"] == 1


def test_read_only_source_has_one_data_statement(monkeypatch):
    from unittest.mock import MagicMock

    from Backend.database import sync

    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = ("yiban", "READ-COMMITTED", 3)
    cursor.__iter__.return_value = [
        (
            "s",
            1,
            101,
            "0000000001",
            "0000000001",
            "林星河",
            1,
            "测试一班",
            "测试专业",
            "测试学院",
            "001",
            101,
        ),
        ("t", None, 21, None, "001", "周老师", None, None, None, None, None, 21),
    ]
    monkeypatch.setattr("pymysql.connect", lambda **kw: conn)
    assert sync.read_directory(DataSource("test.invalid", 3306, "yiban", "user", "dummy")) == (
        STUDENTS[:1],
        TEACHERS[:1],
    )
    assert [c.args[0] for c in cursor.execute.call_args_list] == [
        "START TRANSACTION READ ONLY",
        sync.SOURCE_CHECK,
        sync.DIRECTORY_SELECT,
    ]
    conn.commit.assert_not_called()
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()
