import math
import operator
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.data.source import AcademicFacts
from app.domain.academic.indicators import course_average, repeated_courses
from app.schemas.fenghuo import RuleDecision, WarningRule
from app.schemas.responses import IndicatorSet, WarningResult

OPERATORS = {">=": operator.ge, ">": operator.gt, "<=": operator.le, "<": operator.lt, "==": operator.eq}
LEVELS = ("low", "medium", "high", "critical")


def term_alias(term: str) -> str:
    """Excel uses 1/2, published rule drafts use spring/autumn."""
    year, _, season = term.partition("-")
    other = {"1": "spring", "2": "autumn", "spring": "1", "autumn": "2"}.get(season)
    return f"{year}-{other}" if other else term


def _term_number(term: str) -> int | None:
    year, _, season = term.partition("-")
    half = {"spring": 1, "1": 1, "autumn": 2, "2": 2}.get(season)
    return int(year) * 2 + half if year.isdigit() and len(year) == 4 and half else None


def recent_terms(facts: AcademicFacts) -> list[dict]:
    """Project adjacent terms only. No raw transcripts or unscoped previous_courses."""
    current = _term_number(facts.term)
    if current is None or sum(_term_number(row.term) == current for row in facts.history) > 1:
        return []
    summaries = []
    for offset in range(3):
        if offset == 0:
            term, courses = facts.term, facts.current_courses
        else:
            rows = [item for item in facts.history if _term_number(item.term) == current - offset]
            if len(rows) != 1:
                break
            term, courses = rows[0].term, rows[0].courses
        if not courses:
            break
        if repeated_courses(courses):
            break  # Await a verified final result before aggregation.
        failed = [c for c in courses if c.get("passed") is False]
        required = [c for c in failed if str(c.get("course_type")).strip().lower() in {"required", "必修", "必修课"}]
        summaries.append({
            "term": term, "average": course_average(courses),
            "failed": len(failed), "unknown": sum(type(c.get("passed")) is not bool for c in courses),
            "required_failed": [c.get("course_name") or "未标名必修课" for c in required] if offset == 0 else [],
        })
    return summaries


class RuleSet(BaseModel):
    version: str = Field(min_length=1)
    rules: list[WarningRule]

    @model_validator(mode="after")
    def validate_rules(self):
        if len({rule.rule_id for rule in self.rules}) != len(self.rules):
            raise ValueError("烽火规则 ID 必须唯一")
        if any(rule.field not in IndicatorSet.model_fields or rule.field in {"rank", "failed_course_lower_bound"} for rule in self.rules):
            raise ValueError("烽火规则必须使用数值型学业指标")
        return self


def evaluate_rules(ruleset: RuleSet, *, facts: dict, term: str | None) -> WarningResult:
    decisions = []
    for rule in ruleset.rules:
        if rule.terms is not None and term is not None and {term, term_alias(term)}.isdisjoint(rule.terms):
            continue
        value = facts.get(rule.field)
        if type(value) not in (int, float) or not math.isfinite(value):
            value = None
        # A proven minimum can establish a hit only on an increasing threshold.
        # Never count pending courses as passes or infer a miss from a lower bound.
        minimum = facts.get("failed_course_lower_bound")
        lower_bound_hit = (
            rule.field == "failed_course_count" and value is None
            and rule.operator in {">=", ">"} and type(minimum) is int and minimum > 0
            and (rule.terms is None or term is not None)
            and OPERATORS[rule.operator](minimum, rule.threshold)
        )
        if lower_bound_hit:
            value, status = minimum, "hit"
        elif value is None or (rule.terms is not None and term is None):
            status = "insufficient_data"
        else:
            status = "hit" if OPERATORS[rule.operator](value, rule.threshold) else "miss"
        decisions.append(RuleDecision(rule=rule, status=status, actual_value=value, is_lower_bound=lower_bound_hit))

    hits = [item.rule for item in decisions if item.status == "hit"]
    level: Literal["none", "low", "medium", "high", "critical", "unknown"]
    if hits:
        status, triggered, reason = "hit", True, "命中烽火预警规则"
        level = max((rule.warning_level for rule in hits), key=LEVELS.index)
    elif any(item.status == "insufficient_data" for item in decisions):
        status, triggered, level, reason = "insufficient_data", None, "unknown", "数据不足，无法完成预警判定"
    else:
        status, triggered, level, reason = "miss", False, "none", "未命中烽火预警规则"
        if not decisions:
            reason = "当前学期无适用的烽火预警规则"
    return WarningResult(
        status=status,
        triggered=triggered,
        warning_level=level,
        warning_type="academic_risk",
        triggered_rules=[rule.rule_id for rule in hits],
        reason=reason,
        requires_human_review=triggered is not False,
        ruleset_version=ruleset.version,
        rule_decisions=decisions,
    )
