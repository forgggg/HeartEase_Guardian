import ssl
from unittest.mock import MagicMock

import pytest

from Backend.database import mysql
from scripts import check_database, configure_database


def test_local_config_prompt_preserves_existing_credentials(tmp_path, monkeypatch, capsys):
    path = tmp_path / "database.local.ini"
    path.write_text("[datasource]\nurl=jdbc:mysql://mock.invalid/demo\n"
                    "driver-class-name=com.mysql.cj.jdbc.Driver\nusername=\npassword=\n")
    answers = MagicMock(side_effect=["test-user", "x@;#%=123"])
    monkeypatch.setattr(configure_database, "prompt", answers)
    configure_database.configure(path)
    assert answers.call_args.args[1] is True
    assert path.stat().st_mode & 0o077 == 0
    cfg = mysql.load_datasource(path)
    assert (cfg.username, cfg.password) == ("test-user", "x@;#%=123")
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="保留原配置"):
        configure_database.configure(path)
    assert answers.call_count == 2 and path.read_bytes() == before
    assert cfg.password not in str(capsys.readouterr())


def source(tmp_path, url="jdbc:mysql://mock.invalid:3306/school", driver="com.mysql.cj.jdbc.Driver"):
    path = tmp_path / "sample.ini"
    path.write_text(f"""[datasource]
url = {url}
driver-class-name = {driver}
username = fake-account
password = de%mo#;:@=456
""")
    return mysql.load_datasource(path)


def test_secrets_do_not_require_url_escaping_or_appear_in_errors(tmp_path, monkeypatch, capsys):
    cfg = source(tmp_path)
    assert cfg.password == "de%mo#;:@=456"
    monkeypatch.setattr(check_database, "load_datasource", lambda: cfg)
    connect = MagicMock(side_effect=mysql.pymysql.err.OperationalError(1045, cfg.password + cfg.host + cfg.username))
    monkeypatch.setattr(mysql.pymysql, "connect", connect)
    assert check_database.main([]) == 1
    output = str(capsys.readouterr()) + repr(cfg)
    assert not any(item in output for item in (cfg.password, cfg.host, cfg.username))


def test_tls_failure_does_not_retry_in_plain_text(tmp_path, monkeypatch, capsys):
    cfg = source(tmp_path)
    monkeypatch.setattr(check_database, "load_datasource", lambda: cfg)
    connect = MagicMock(side_effect=mysql.pymysql.err.OperationalError(2026, cfg.host))
    monkeypatch.setattr(mysql.pymysql, "connect", connect)
    assert check_database.main(["--schema"]) == 1
    connect.assert_called_once()
    assert connect.call_args.kwargs["ssl"].check_hostname
    message = capsys.readouterr().err
    assert "TLS" in message and cfg.host not in message


def test_old_driver_stops_before_login(tmp_path, monkeypatch):
    cfg = source(tmp_path)
    connect = MagicMock()
    monkeypatch.setattr(mysql.pymysql, "connect", connect)
    monkeypatch.setattr(mysql.pymysql, "VERSION", (1, 1, 0))
    with pytest.raises(mysql.ConfigurationError, match="升级 PyMySQL"):
        mysql.check(cfg)
    connect.assert_not_called()


@pytest.mark.parametrize("value", [
    "jdbc:postgresql://host/db", "jdbc:mysql://user:password@host/db",
    "jdbc:mysql://host/db?ssl=false", "jdbc:mysql://host:99999/db", "jdbc:mysql://host/",
])
def test_bad_dsn_is_rejected_before_connecting(tmp_path, value):
    with pytest.raises(mysql.ConfigurationError) as error:
        source(tmp_path, value)
    assert value not in str(error.value)


def test_readonly_transaction_schema_check_and_rollback(tmp_path, monkeypatch):
    cfg = source(tmp_path)
    connect = MagicMock()
    conn = connect.return_value
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (1,)
    monkeypatch.setattr(mysql.pymysql, "connect", connect)
    assert mysql.check(cfg) == []
    args = connect.call_args.kwargs
    assert args["ssl"].verify_mode == ssl.CERT_REQUIRED and args["ssl"].check_hostname
    assert not args["local_infile"]
    assert [call.args[0] for call in cursor.execute.call_args_list] == ["START TRANSACTION READ ONLY", "SELECT 1"]
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()
    cursor.fetchall.return_value = [(t, c) for t, cols in mysql.CHAT_COLUMNS.items() for c in cols if c != "resume"]
    assert mysql.check(cfg, schema=True) == ["chat_task.resume"]
    assert "information_schema.columns" in cursor.execute.call_args.args[0]
    cursor.execute.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        mysql.check(cfg)
    assert conn.rollback.call_count == conn.close.call_count == 3
    conn.commit.assert_not_called()


def test_missing_password_or_malformed_file_does_not_expose_settings(tmp_path):
    path = tmp_path / "invalid.ini"
    for content in ("bad-secret", "[datasource]\nurl=jdbc:mysql://mock.invalid/db\n"
                    "driver-class-name=com.mysql.cj.jdbc.Driver\nusername=bad-secret\npassword=\n"):
        path.write_text(content)
        with pytest.raises(mysql.ConfigurationError) as exc:
            mysql.load_datasource(path)
        assert "bad-secret" not in str(exc.value)


def test_application_metric_requires_both_grants_and_binds_the_field(monkeypatch, tmp_path):
    from datetime import date
    from decimal import Decimal
    from Backend.common.identity import Principal
    from Backend.database import academic

    cfg = source(tmp_path)
    connect = MagicMock()
    monkeypatch.setattr(academic, "read_only", connect)
    cursor = connect.return_value.__enter__.return_value
    actor = Principal("demo", "test", "", "counselor", 1, frozenset({"s1"}))
    with pytest.raises(PermissionError):
        academic.read_metric(cfg, actor, "s2", "2026-2", "gpa")
    with pytest.raises(ValueError):
        academic.read_metric(cfg, actor, "s1", "2026-2", "unknown")
    connect.assert_not_called()
    cursor.fetchone.return_value = None
    with pytest.raises(PermissionError):
        academic.read_metric(cfg, actor, "s1", "2026-2", "gpa")
    cursor.fetchone.return_value = (None, None)
    assert academic.read_metric(cfg, actor, "s1", "2026-2", "gpa") is None
    cursor.fetchone.return_value = (Decimal("3.4"), date(2026, 12, 1))
    assert academic.read_metric(cfg, actor, "s1", "2026-2", "gpa").value == Decimal("3.4")
    sql, params = cursor.execute.call_args.args
    assert params == ("demo", "s1", "2026-2") and "f.gpa" in sql and "average_score" not in sql
    connect.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        academic.read_metric(cfg, actor, "s1", "2026-2", "gpa")
