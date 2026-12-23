"""Boundaries for advisory judgments, separate from the persisted alert rules."""

import json
from datetime import date

import pytest
from pydantic import ValidationError

from Backend.fenghuo.assessment import Assessment, Term, combine, failure_streak, grade_trend
from Backend.fenghuo.graduation import Course, read_requirements
from Backend.fenghuo.program import MOCK
from Backend.fenghuo.signals import Snapshot, assess_term


def term(label, score, failed=0, unknown=0, required=()):
    return Term(term=label, average=score, failed=failed, unknown=unknown, required_failed=list(required))


def snapshot(terms):
    return Snapshot(student_id="demo", class_name="一班", source_kind="mock",
                    purpose="risk", term="2026-2", terms=terms)


@pytest.mark.parametrize("scores, level, evidence", [
    ([86.1, 95.1], "none", "尚不能认定为连续下降"),
    ([80, 90], "medium", "下降 10 分"),
    ([80, 81, 82], "medium", "连续两次下降"),
    ([80, 81, 81], "none", "下降 1 分"),
    ([80, 79], "none", "上升 1 分"),
    ([80, None, 82], "unknown", "缺少相邻"),
    ([None, 90], "unknown", "缺少所查学期"),
])
def test_term_comparison(scores, level, evidence):
    terms = [term(key, score) for key, score in zip(("2026-2", "2026-spring", "2025-2"), scores)]
    result = grade_trend(terms)
    assert result.level == level and evidence in result.text
    assert result.complete == (level != "unknown")


@pytest.mark.parametrize("terms", [
    [term("2026-1", 90)],
    [term("2026-2", 80), term("2025-2", 90)],
    [term("2026-2", 80), term("2026-autumn", 90)],
    [term("2026-2", 80, required=["必修课"])],
])
def test_invalid_or_unaligned_transcript_is_rejected(terms):
    with pytest.raises(ValidationError):
        snapshot(terms)


def test_confirmed_failure_is_retained_without_a_false_negative_or_streak():
    current = term("2026-2", 70, failed=1)
    previous = term("2026-1", 75)
    assert failure_streak([current, previous]).level == "medium"
    assert failure_streak([term("2026-2", 70, 1, required=["物理"]), previous]).level == "high"
    streak = failure_streak([current, term("2026-1", 75, 2)])
    assert streak.level == "high" and "连续 2 个学期" in streak.text
    unclear = failure_streak([current, term("2026-1", 75, unknown=1)])
    assert not unclear.complete and "无法判断" in unclear.text
    assert assess_term(snapshot([current])).level == "medium"
    missing = assess_term(snapshot([term("2026-2", None, unknown=1)]))
    assert not missing.complete and missing.level == "unknown" and "低风险" not in missing.text


def test_grades_only_merge_for_complete_aligned_snapshots():
    academic = Assessment("medium", "学期依据", True)
    graduation = Assessment("high", "毕业依据", True)
    assert combine(academic, graduation, same_date=True).level == "high"
    different = combine(academic, graduation, same_date=False)
    assert not different.complete and different.level == "unknown"
    assert all(s in different.text for s in ["暂不合并定级", "学期依据", "毕业依据"])
    assert not combine(academic, Assessment("high", "补修依据", False), same_date=True).complete


AS_OF = date(2026, 5, 1)
AUDIT = date(2026, 6, 15)
BASE = dict(course_id="C1", name="专业实训", credits=2, status="failed", offered=True,
            registered=False, registration_opens="2026-04-20", registration_closes=AS_OF,
            exam_on="2026-06-01", recognition_on=AUDIT)


@pytest.mark.parametrize("changes,level,complete,evidence", [
    ({}, "medium", True, "按时报名并通过后有望赶上审核"),
    ({"registered": True}, "medium", True, "已报名重修"),
    ({"recognition_on": "2026-06-18"}, "high", True, "晚 3 天"),
    ({"registration_closes": "2026-04-30"}, "high", True, "已错过"),
    ({"recognition_on": None}, "medium", False, "待核实成绩认定日"),
    ({"registration_opens": "2026-05-02"}, "medium", False, "冲突"),
    ({"offered": False, "registration_opens": None, "registration_closes": None,
      "exam_on": None, "recognition_on": None}, "high", True, "未开课"),
])
def test_retake_window(changes, level, complete, evidence):
    result = Course(**{**BASE, **changes}).check(AS_OF, AUDIT)
    assert (result.level, result.complete) == (level, complete)
    assert evidence in result.text


def test_unverified_audit_date_cannot_be_treated_as_timely():
    course = Course(**BASE)
    assert "待核实毕业审核日" in course.check(AS_OF, None).text
    assert "审核日已过" in course.check(AS_OF, date(2026, 4, 30)).text


def test_supplement_scope_and_credit_denominators(tmp_path):
    sid = "202210700001"
    plan = "mock-cs-plan-2022-v1"
    source = json.loads((MOCK / "fenghuo/graduation.json").read_text())
    original = source["students"][sid]
    path = tmp_path / "graduation.json"

    def load(**changes):
        source["students"][sid] = {**original, **changes}
        path.write_text(json.dumps(source))
        return read_requirements(path, sid, plan, AS_OF, 154)

    assert load(as_of="2026-04-30") is None
    assert load(plan="other") is None
    assert load(required_earned=155) is None
    assert load(outstanding=original["outstanding"] * 2) is None
    detail = load().assess(128, 6, show_dates=True)
    assert detail.level == "high" and detail.complete
    assert "尚差 4 学分" in detail.text and "两项缺口不相加" in detail.text
    assert "模拟毕业审核日" in detail.text and "晚 3 天" in detail.text
    assert read_requirements(path, "other", plan, AS_OF, 154) is None


def test_lower_bound_in_individual_and_batch_still_reports_pending_course():
    from Backend.fenghuo.screening import Roster, screen

    data = snapshot([term("2026-2", None, failed=2, unknown=1), term("2026-1", 75)]).model_dump()
    condition = dict(field="failed_course_count", operator=">=", threshold=2, status="hit",
                     actual_value=2, is_lower_bound=True)
    data["signal"] = dict(version="integration-demo-v1", level="high", conditions=[condition])
    case = Snapshot.model_validate(data)
    assessment = assess_term(case)
    assert assessment.level == "high" and not assessment.complete
    assert "至少 2" in assessment.text and "1 门课程的通过状态待核实" in assessment.text
    result = screen(Roster(purpose="risk", rows=[dict(student_id=case.student_id, data=case)]), "academic")
    assert result.incomplete == 1 and result.findings[0].level == "high"
    assert "至少 2" in result.findings[0].evidence and "待核实" in result.findings[0].evidence
    for bad in [dict(actual_value=3), dict(operator="=="), dict(field="absence_count"), dict(status="miss")]:
        data["signal"]["conditions"] = [condition | bad]
        with pytest.raises(ValidationError):
            Snapshot.model_validate(data)
