from pathlib import Path

from app.data.mock_source import MockAcademicDataSource
from app.domain.academic.indicators import calculate_indicators


DATA = Path(__file__).parents[1] / "app" / "data" / "mock" / "academic.json"


def test_calculates_required_indicators():
    facts = MockAcademicDataSource(DATA).get_facts("S001", "2026-autumn")
    result = calculate_indicators(facts)
    assert result.average_score == 62.4
    assert result.previous_average_score == 74.0
    assert result.average_score_change == -11.6
    assert result.failed_course_count == 3
    assert result.core_failed_course_count == 2
    assert result.absence_count == 8
    assert result.earned_credits == 48
    assert result.credit_completion_rate == 0.8
    assert result.remedial_course_count == 1
    assert result.retake_course_count == 1


def test_missing_data_remains_unknown():
    facts = MockAcademicDataSource(DATA).get_facts("S003", "2026-autumn")
    result = calculate_indicators(facts)
    assert result.previous_average_score is None
    assert result.average_score_change is None
    assert result.absence_count is None
    assert result.credit_completion_rate is None


def test_excel_missing_absence_and_partial_totals_stay_unknown():
    from dataclasses import replace

    from app.agents.profile import RuleBasedProfileAgent
    from app.data.excel_source import ExcelAcademicDataSource

    facts = MockAcademicDataSource(DATA).get_facts("S001", "2026-autumn")
    read = ExcelAcademicDataSource._attendance
    zero = read({"absence_count": "0", "course_id": facts.current_courses[0]["course_id"]})
    assert calculate_indicators(replace(facts, attendance=[zero])).absence_count == 0
    assert calculate_indicators(replace(facts, attendance=[])).absence_count is None
    for value in (None, "", "未登记", -1, "1.5", True):
        missing = read({"absence_count": value})
        assert missing["absence_count"] is None
        assert calculate_indicators(replace(facts, attendance=[zero, missing])).absence_count is None
    profile = RuleBasedProfileAgent().build_profile(replace(facts, attendance=[zero]))
    assert profile.course_facts[0].absence_count == 0
    assert profile.course_facts[1].absence_count is None


def test_unresolved_course_status_cannot_be_counted_as_passed_or_failed():
    from dataclasses import replace

    from app.data.excel_source import ExcelAcademicDataSource

    facts = MockAcademicDataSource(DATA).get_facts("S001", "2026-autumn")
    read = ExcelAcademicDataSource._course
    assert read({"score": 62})["passed"] is True
    assert read({"passed": "不及格"})["passed"] is False
    unknown = read({"passed": "待定", "score": 89, "course_type": "core"})
    assert unknown["passed"] is None
    result = calculate_indicators(replace(facts, current_courses=[unknown]))
    assert result.failed_course_count is None and result.core_failed_course_count is None
