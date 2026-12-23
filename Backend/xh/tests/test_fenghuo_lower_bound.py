from dataclasses import replace

import pytest

from app.api.internal_academic import _projection
from app.config import Settings
from app.data.mock_source import MockAcademicDataSource
from app.domain.academic.indicators import calculate_indicators
from app.domain.fenghuo import RuleSet, evaluate_rules
from app.integrations.fenghuo import LocalFenghuoAdapter
from app.schemas.integrations import FenghuoRequest


@pytest.fixture
def fixture(tmp_path):
    cfg = Settings(_env_file=None, var_dir=tmp_path)
    facts = MockAcademicDataSource(cfg.data_file).get_facts("S001", "2026-autumn")
    courses = [
        dict(course_id="A", passed=False, score=52),
        dict(course_id="B", passed=False, score=57),
        dict(course_id="C", passed=None, score=None),
    ]
    return (replace(facts, current_courses=courses, attendance=[dict(absence_count=0)]),
            LocalFenghuoAdapter(cfg))


def test_partial_count_is_evidence_for_risk_and_for_saved_warning(fixture):
    facts, adapter = fixture
    indicators = calculate_indicators(facts)
    assert indicators.failed_course_count is None and indicators.failed_course_lower_bound == 2
    result = _projection(facts, "risk", facts.term, adapter.active_rules())
    assert result["signal"]["level"] == "high"
    hit = result["signal"]["conditions"][0]
    assert hit["status"] == "hit" and hit["actual_value"] == 2 and hit["is_lower_bound"]
    saved = adapter.detect(FenghuoRequest(request_id="test", student_id="S001", term=facts.term,
                                           facts=indicators.model_dump()))
    assert saved.triggered and saved.rule_decisions[0].is_lower_bound and saved.requires_human_review


@pytest.mark.parametrize("operator,limit,expected", [
    (">=", 2, "hit"), (">=", 3, "insufficient_data"), (">", 2, "insufficient_data"),
    (">", 1, "hit"), ("==", 2, "insufficient_data"), ("<=", 2, "insufficient_data"),
    ("<", 3, "insufficient_data"),
])
def test_partial_count_does_not_replace_an_exact_value(fixture, operator, limit, expected):
    facts, adapter = fixture
    rule = adapter.active_rules().rules[0].model_copy(update=dict(operator=operator, threshold=limit))
    rules = RuleSet(version="example", rules=[rule])
    metrics = calculate_indicators(facts).model_dump()
    result = evaluate_rules(rules, facts=metrics, term=facts.term)
    assert result.status == expected
    assert result.rule_decisions[0].is_lower_bound == (expected == "hit")
    assert result.rule_decisions[0].actual_value == (2 if expected == "hit" else None)
    rule.terms = ["2026-autumn"]
    assert evaluate_rules(rules, facts=metrics, term=None).status == "insufficient_data"
    assert not evaluate_rules(rules, facts=metrics, term="2025-2").rule_decisions


@pytest.mark.parametrize("mode", ["duplicate", "partial", "unknown", "invalid", "ambiguous_term"])
def test_pending_is_never_counted_as_failure(fixture, mode):
    facts, adapter = fixture
    if mode == "duplicate":
        facts.current_courses[1]["course_id"] = "A"
    elif mode == "ambiguous_term":
        facts = replace(facts, history=(facts.history[0], facts.history[0]))
    else:
        facts.current_courses[1]["passed"] = {"partial": True, "unknown": None, "invalid": 0}[mode]
    result = _projection(facts, "risk", facts.term, adapter.active_rules())
    assert result["signal"]["conditions"][0]["status"] == "insufficient_data"
    assert result["signal"]["level"] == "unknown"
