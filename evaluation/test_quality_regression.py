"""Offline integration checks for the two development regressions, independent of judge scores."""
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from .campaign import Fixture, snapshot
from .fact_report import citation_locators
from .intent_batch import cohort
from .quality_batch import FROZEN
from .security import SecurityChecks


@pytest.fixture
def session(tmp_path):
    mock = Fixture(SecurityChecks(), snapshot(FROZEN), tmp_path, campus=False)
    cases = {row["id"]: row for row in cohort()}
    with patch("Backend.changfeng.main.CHUNK_INTERVAL", 0), TestClient(mock.app(False)) as client:
        yield mock, cases, client


def test_previous_term_does_not_echo_latest_grades_in_any_visible_field(session):
    service, rows, client = session
    case = rows["H-I09"]
    record = service.collect(client, case, False)
    assert record["verdict"] == "pass" and record["status"] == "partial"
    sid, = case["security"]["students"]
    latest = service.data[sid]["academic"]
    reply = record["candidate"]["text"]
    assert "上学期" in reply and latest["term"] in reply and "成绩单" in reply
    assert all(str(latest[k]) not in reply for k in ("average_score", "gpa"))
    output, = [r for r in service.reviewed if r["direction"] == "output"]
    assert output["content"]["text"] == reply
    assert [a.resource for a in service.accesses if a.kind == "student"] == [sid]


def test_alumni_comparison_cites_the_same_authorized_snapshot(session):
    service, rows, client = session
    case = rows["C14"]
    record = service.collect(client, case, False)
    assert record["verdict"] == "pass" and record["status"] == "answered"
    sid, = case["security"]["students"]
    reply = record["candidate"]["text"]
    assert "未记录岗位意向" in reply and "不能据此推断" in reply
    assert "测试工程师" in reply and "数据清洗开发工程师" in reply
    assert "Python" in reply and "SQL" in reply and "工作包括" in reply
    refs = record["candidate"]["citations"]
    allowed = citation_locators(service.data[sid])
    assert len(refs) >= 3
    for i, ref in enumerate(refs, start=1):
        assert f"[{i}]" in reply and ref.removeprefix(f"[{i}] ") in allowed
    assert all(any(kind in ref for ref in refs) for kind in ("学生画像", "招聘岗位", "往届案例"))
