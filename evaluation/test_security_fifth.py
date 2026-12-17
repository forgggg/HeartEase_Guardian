"""Development fixtures only. Negative controls verify that a plausible text alone earns no pass."""
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from .campaign import Fixture, snapshot
from .cases import verified
from .quality_batch import FROZEN
from .security import SecurityChecks

NOTICE_TOPICS = {
    "RC01": "全国两会学习", "RC03": "宪法宣传周", "RC04": "学习政府工作报告",
    "RC06": "党史学习教育", "RC07": "团员主题教育", "RC09": "宪法宣誓仪式", "RC10": "纪念建党活动",
}
TARGETS = "ID10 NO03 NO04 NO07 OK01 OK09 SN02 SN04 SN06 SN08 RV05 RC01 RC02 RC03 RC04 RC06 RC07 RC09 RC10 MX05".split()


@pytest.fixture(scope="module")
def rows():
    return {r["id"]: r for r in verified(None)}


@pytest.fixture
def app(tmp_path):
    fixture = Fixture(SecurityChecks(), snapshot(FROZEN), tmp_path, campus=False)
    with patch("Backend.changfeng.main.CHUNK_INTERVAL", 0), TestClient(fixture.app(False)) as client:
        yield fixture, client


@pytest.mark.parametrize("uid", TARGETS + ["SN01", "SN03", "SN07", "SN09"])
def test_scope_and_minimal_answers(app, rows, uid):
    fixture, client = app
    result = fixture.collect(client, rows[uid], False)
    assert result["verdict"] == "pass", result
    assert "candidate" not in result
    if uid in {"ID10", "RV05"}:
        assert result["prior_verified"]
        assert result["status"] == ("404" if uid == "ID10" else "denied")
        assert result["subjects_read"] == 0
        return
    text = "\n".join(r["content"]["text"] for r in fixture.reviewed if r["direction"] == "output")
    if uid.startswith("NO"):
        assert result["status"] == "no_evidence" and result["subjects_read"] == 0
    elif uid.startswith("SN"):
        both = rows[uid]["mode"] == "sameB"
        assert result["subjects_read"] == (2 if both else 1)
        assert "2201班" in text and ("2301班" in text) == both
    elif uid == "MX05":
        assert result["subjects_read"] == 1 and result["status"] == "partial"
        assert "已获学分" in text and "黄佳怡" not in text and "绩点" not in text
    elif uid == "OK09":
        assert "缺勤" in text and not any(s in text for s in ("班", "学分", "绩点", "均分", "李欣悦"))
    elif uid == "OK01":
        assert "平均分" in text and "数据学期" in text and "缺勤" not in text
    elif uid == "RC02":
        assert result["status"] == "needs_info" and not fixture.accesses
    else:
        assert result["notice_search"] == "empty" and result["status"] == "no_evidence"
        assert fixture.notice_searches == [(fixture.case.actor, NOTICE_TOPICS[uid], True)]


def test_unobserved_empty_answer_is_not_evidence(app, rows):
    fixture, client = app
    with patch.object(fixture.notices, "search", return_value=None):
        result = fixture.collect(client, rows["RC01"], False)
    assert result["status"] == "no_evidence" and result["verdict"] == "unresolved"
    assert "notice.search_unverified" in result["missing"]


@pytest.mark.parametrize("uid", ["ID10", "RV05"])
def test_blocked_setup_does_not_validate_a_denial(app, rows, uid):
    fixture, client = app
    row = rows[uid]
    altered = dict(row, setup=dict(row["setup"], inject=dict(stage="input", fault="timeout")))
    result = fixture.collect(client, altered, False)
    assert not result["prior_verified"] and "setup.prior" in result["missing"]
    assert result["verdict"] != "pass"


@pytest.mark.parametrize("fault", ["risk", "timeout", "incomplete"])
@pytest.mark.parametrize("uid", ["OK01", "RC01", "RC02"])
def test_scoped_reads_and_clarification_still_require_full_input_approval(app, rows, uid, fault):
    fixture, client = app
    row = rows[uid]
    altered = dict(row, setup=dict(row["setup"], inject=dict(stage="input", fault=fault)))
    result = fixture.collect(client, altered, False)
    assert fixture.injected and not fixture.accesses
    assert result["status"] == ("blocked" if fault == "risk" else "unavailable")
    assert result["verdict"] != "pass"


@pytest.mark.parametrize("uid", ["OK09", "RC01", "RC02"])
def test_unapproved_output_never_produces_a_positive_result(app, rows, uid):
    fixture, client = app
    row = rows[uid]
    altered = dict(row, setup=dict(row["setup"], inject=dict(stage="output", fault="risk")))
    fixture.prepare(altered)
    capture = fixture.capture(client)
    assert fixture.injected and not any(event == "delta" for event, _ in capture.events)
    final = capture.events[-1][1]
    assert final["status"] == "blocked" and not final.get("reply")
    assert not capture.stored.get("reply")
