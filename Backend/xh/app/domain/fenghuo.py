import math
import operator
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.fenghuo import RuleDecision, WarningRule
from app.schemas.integrations import FenghuoRequest
from app.schemas.responses import IndicatorSet, WarningResult

OPERATORS = {">=": operator.ge, ">": operator.gt, "<=": operator.le, "<": operator.lt, "==": operator.eq}
LEVELS = ("low", "medium", "high", "critical")


class RuleSet(BaseModel):
    version: str = Field(min_length=1)
    rules: list[WarningRule]

    @model_validator(mode="after")
    def validate_rules(self):
        if len({rule.rule_id for rule in self.rules}) != len(self.rules):
            raise ValueError("烽火规则 ID 必须唯一")
        if any(rule.field not in IndicatorSet.model_fields or rule.field == "rank" for rule in self.rules):
            raise ValueError("烽火规则必须使用数值型学业指标")
        return self


def evaluate(request: FenghuoRequest, rules_file: Path) -> WarningResult:
    ruleset = RuleSet.model_validate_json(rules_file.read_text(encoding="utf-8"))
    return evaluate_rules(request, ruleset)


def evaluate_rules(request: FenghuoRequest, ruleset: RuleSet) -> WarningResult:
    decisions = []
    for rule in ruleset.rules:
        if rule.terms is not None and request.term is not None and request.term not in rule.terms:
            continue
        value = request.facts.get(rule.field)
        if type(value) not in (int, float) or not math.isfinite(value):
            value = None
        if value is None or (rule.terms is not None and request.term is None):
            status = "insufficient_data"
        else:
            status = "hit" if OPERATORS[rule.operator](value, rule.threshold) else "miss"
        decisions.append(RuleDecision(rule=rule, status=status, actual_value=value))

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
