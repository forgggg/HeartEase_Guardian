"""All fixtures are synthetic. These tests never connect to a network database."""
import hashlib
import json
import time
from dataclasses import replace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from Backend.changfeng.tests.test_chat import events
from Backend.common.config import Settings
from Backend.common.main import create_app
from Backend.common.tests.test_identity import login, session
from Backend.common.tests.test_intent_dispatch_v2 import contact_model
from Backend.database import mysql, yiban
from Backend.moderation.review import SemanticResult

SOURCE = mysql.DataSource("mock.invalid", 3306, "yiban", "user", "secret")
ACTOR = "yiban_" + "a" * 16
REF = "b" * 32
OTHER = "c" * 32
NUM = "0000000001"


@pytest.fixture
def directory(tmp_path):
    path = tmp_path / "grant.json"
    grant = yiban.Binding(
        mode="yiban_test", actor=ACTOR, token_digest=hashlib.sha256(b"first").hexdigest(),
        source=yiban.endpoint(SOURCE), teacher_id=10, teacher_ref="d" * 32,
        rows={REF: 1}, fields=sorted(yiban.FIELDS), enabled=True, expires=int(time.time()) + 3600,
    )
    path.write_text(grant.model_dump_json())
    path.chmod(0o600)
    return yiban.YibanDirectory(SOURCE, path)


def test_grant_pinned_and_bounded(directory):
    grant = directory.binding()
    assert not directory.lookup(ACTOR).permissions
    assert directory.verify("legacy") is None
    assert directory.verify("first") == ACTOR
    assert not directory.lookup(ACTOR + "1")
    with pytest.raises(mysql.ConfigurationError):
        yiban.YibanDirectory(replace(SOURCE, host="other.invalid"), directory.grant_file)
    for updates in ({"rows": {}}, {"rows": {REF: 1, OTHER: 1}}, {"fields": ["phone"]},
                    {"rows": {f"{n:032x}": n for n in range(1, 22)}}):
        with pytest.raises(ValueError):
            yiban.Binding.model_validate({**grant.model_dump(), **updates})
    for changes in ({"enabled": False}, {"expires": 1}):
        directory.grant_file.write_text(grant.model_copy(update=changes).model_dump_json())
        assert not directory.verify("first")
        assert not directory.lookup(ACTOR)
    directory.grant_file.chmod(0o644)
    with pytest.raises(mysql.ConfigurationError):
        directory.binding()


def test_rotate_login_preserves_only_the_same_scope(directory):
    initial = directory.binding()
    legacy = json.dumps(initial.model_dump(exclude={"grant_nonce"}), sort_keys=True)
    original_revision = int.from_bytes(hashlib.sha256(legacy.encode()).digest()[:8], "big")
    rotated = initial.with_token("second").with_token("third")
    assert original_revision == initial.revision == rotated.revision
    assert rotated.login_revision != initial.login_revision
    assert rotated.model_dump(exclude={"grant_nonce", "token_digest"}) == initial.model_dump(
        exclude={"grant_nonce", "token_digest"})
    for change in ({"rows": {OTHER: 2}}, {"teacher_id": 11}, {"enabled": False},
                   {"expires": initial.expires + 1}, {"actor": "yiban_" + "d" * 16}):
        assert rotated.model_copy(update=change).revision != original_revision
    with pytest.raises(ValueError):
        initial.with_token(" ")


def test_explicit_plaintext_is_scoped_and_rollback_is_mandatory(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr(mysql.pymysql, "connect", connect)
    with pytest.raises(mysql.ConfigurationError):
        with mysql.read_only(replace(SOURCE, database="other"), plaintext_yiban_test=True):
            pass
    connect.assert_not_called()
    with pytest.raises(RuntimeError):
        with mysql.read_only(SOURCE, plaintext_yiban_test=True) as cursor:
            cursor.execute.assert_called_once_with("START TRANSACTION READ ONLY")
            raise RuntimeError
    assert connect.call_args.kwargs["ssl_disabled"] is True
    connect.return_value.rollback.assert_called_once()
    connect.return_value.close.assert_called_once()
    connect.return_value.commit.assert_not_called()
    with mysql.read_only(SOURCE):
        pass
    assert "ssl" in connect.call_args.kwargs and "ssl_disabled" not in connect.call_args.kwargs


def test_offline_provision_has_no_hidden_fallback_or_truncation(monkeypatch):
    reader = MagicMock()
    cur = reader.return_value.__enter__.return_value
    monkeypatch.setattr(yiban, "read_only", reader)
    with pytest.raises(ValueError):
        yiban.select_group(SOURCE, limit=21, plaintext=False)
    reader.assert_not_called()
    cur.fetchone.return_value = (10, "d" * 32, 2)
    cur.fetchall.return_value = [(1, REF)]
    with pytest.raises(ValueError):
        yiban.select_group(SOURCE, limit=20, plaintext=False)
    cur.fetchall.return_value = [(1, REF), (2, OTHER)]
    assert yiban.select_group(SOURCE, limit=20, plaintext=False)[2] == {REF: 1, OTHER: 2}
    assert all(call.args[0].startswith("SELECT ") for call in cur.execute.call_args_list)


def test_live_intersection_and_binding_change(directory, monkeypatch):
    select = MagicMock(return_value=[])
    monkeypatch.setattr(directory, "_select", select)

    def read(op, **fields):
        return directory.read(ACTOR, "career", op, "r", **fields)

    for op in ("contacts", "contact_visibility", "fenghuo"):
        assert read(op)[0] == 403
    assert directory.read("legacy", "career", "roster", "r", student_ids=[REF])[0] == 403
    assert read("roster", student_ids=[REF, OTHER])[0] == 403
    assert read("profile", student_id=REF, view="phone")[0] == 403
    select.assert_not_called()
    assert read("visibility", student_ids=[REF]) == (200, {"student_ids": []})
    assert read("roster", student_ids=[REF])[0] == 403
    assert read("resolve", student_ref="测试名字")[1] == {"student_ids": []}
    stmt, args = select.call_args.args
    assert "测试名字" not in stmt and args[-1] == "测试名字" and args[2] == (1,)
    assert "s.col_in_school=1" in stmt and "s.col_instructor" in stmt and "q.col_id=%s" in stmt
    select.return_value = [(1, OTHER)]
    assert read("visibility", student_ids=[REF])[0] == 403
    grant = directory.binding()
    directory.grant_file.write_text(grant.model_copy(update={"rows": {REF: 1, OTHER: 2}}).model_dump_json())
    select.return_value = [(1, REF), (2, OTHER)]
    assert read("resolve", student_ref="测试名字")[0] == 409

    def changed(*args):
        directory.grant_file.write_text(grant.model_dump_json())
        return [(1, REF)]
    select.side_effect = changed
    assert read("visibility", student_ids=[REF])[0] == 403


def settings(directory):
    return Settings(_env_file=None, data_source="yiban", auth_mode="yiban_test", review_provider="ollama",
                    db_path=directory.grant_file.parent / "chat.sqlite3", yiban_access_file=directory.grant_file,
                    intent_preview=True, dev_tokens={"legacy": "old"})


def test_refuse_mixed_backends(directory):
    cfg = settings(directory)
    for updates in ({"env": "prod"}, {"data_source": "mysql"}, {"auth_mode": "mock"},
                    {"demo_reply": True}, {"review_provider": "rules-only"}):
        with pytest.raises(ValueError):
            create_app(cfg.model_copy(update=updates))
    with pytest.raises(ValueError):
        create_app(cfg, career_transport=MagicMock())


def test_chat_replay_revocation_and_outage(monkeypatch, directory):
    cfg = settings(directory)
    monkeypatch.setattr("Backend.common.main.load_datasource", lambda path: SOURCE)
    active, online = True, True
    reviews = []

    async def review(request):
        reviews.append(request)
        return SemanticResult(verdict="allow", reviewed_fields=set(request.content), risk_labels=set())

    def select(self, statement, parameters):
        assert statement.startswith("SELECT ")
        if not online:
            raise yiban.DatabaseUnavailable
        if statement == yiban.CHECK or not active:
            return []
        projection = statement.split(" FROM ")[0]
        row = [1, REF]
        if "p.col_name" in projection:
            row.append("林星河")
        if "s.col_class" in projection:
            row.append("测试一班")
        if ",s.col_personal_id" in projection.removeprefix(yiban.KEYS):
            row.append(NUM)
        if "s.col_major" in projection:
            row.append("示例专业")
        if "s.col_college" in projection:
            row.append("示例学院")
        return [tuple(row)]

    monkeypatch.setattr(yiban.YibanDirectory, "_select", select)
    with TestClient(create_app(cfg, semantic_review=review, intent_model=contact_model())) as client:
        page = client.get("/").text
        assert 'data-directory="yiban"' in page and "xaut" not in page and "data-preview-token=" not in page
        assert client.get("/health/ready").json()["transport"] == "tls"
        assert client.post("/v1/auth/login", headers={"Authorization": "Bearer old"}).status_code == 401
        headers = login(client)
        path = session(client, headers)
        first = uuid4().hex

        def ask(text, key=None):
            frames = events(client.post(path, headers=headers, json={"message": text,
                                                                     "client_message_id": key or uuid4().hex}))
            result = frames[-1][1]
            assert frames[-1][0] == "done"
            assert "".join(f["text"] for event, f in frames if event == "delta") == result.get("reply", {}).get("text", "")
            return result

        roster = ask("我都带哪些学生", first)
        assert "林星河" in str(roster) and NUM not in str(roster)
        assert NUM in str(ask("他们的学号呢"))
        profile = ask("查询学号" + NUM + "的个人信息")
        for value in ("示例学院", "示例专业", NUM, "林星河", "测试一班"):
            assert value in str(profile)
            assert value not in str(reviews)
            assert value.encode() not in cfg.db_path.read_bytes()
        assert "完整提问：查询学号【编号已隐藏】的个人信息" in str(reviews)
        assert len(reviews) == 6
        assert "示例专业" in str(ask("他是什么专业"))
        assert "测试一班" in str(ask("他在哪个班"))
        for value in ("示例专业", "测试一班", NUM):
            assert value not in str(reviews) and value.encode() not in cfg.db_path.read_bytes()
        assert ask("那他们的邮箱呢")["status"] == "denied"
        assert NUM in client.get(path, headers=headers).text
        directory.grant_file.write_text(directory.binding().with_token("second").model_dump_json())
        assert client.get(path, headers=headers).status_code == 401
        assert client.post("/v1/auth/login", headers={"Authorization": "Bearer first"}).status_code == 401
        headers = login(client, "second")
        assert NUM in client.get(path, headers=headers).text
        assert "林星河" in str(ask("我都带哪些学生", first))
        online = False
        assert client.get("/health/ready").status_code == 503
        assert ask("我都带哪些学生", first)["status"] == "unavailable"
        online = True
        assert "林星河" in str(ask("我都带哪些学生", first))
        active = False
        assert ask("我都带哪些学生", first)["status"] == "denied"
        assert NUM not in client.get(path, headers=headers).text
        grant = directory.binding()
        directory.grant_file.write_text(grant.model_copy(update={"enabled": False}).model_dump_json())
        assert client.get(path, headers=headers).status_code == 401
