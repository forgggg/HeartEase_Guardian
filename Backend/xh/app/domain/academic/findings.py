from __future__ import annotations

import json
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.responses import Finding, IndicatorSet, Severity

DEFAULT_RULES_FILE = Path(__file__).parent / "rules" / "academic_rules.json"


class AcademicRule(BaseModel):
    rule_id: str
    version: str
    enabled: bool = True
    signal_type: str
    field: str
    operator: Literal[">=", ">", "<=", "<", "=="]
    threshold: float
    severity: Severity
    priority: int = Field(ge=1, le=5)
    hit_text: str


class AcademicRuleSet(BaseModel):
    ruleset_id: str
    version: str
    effective_from: str
    rules: list[AcademicRule]

    @model_validator(mode="after")
    def validate_rules(self):
        identifiers = [rule.rule_id for rule in self.rules]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("rule_id必须唯一")
        unknown_fields = {
            rule.field for rule in self.rules if rule.field not in IndicatorSet.model_fields
        }
        if unknown_fields:
            raise ValueError(f"规则引用了未知指标：{sorted(unknown_fields)}")
        return self


class AcademicSignalEngine(ABC):
    @abstractmethod
    def evaluate(self, indicators: IndicatorSet) -> list[Finding]: ...


class ConfigurableAcademicSignalEngine(AcademicSignalEngine):
    """Loads one versioned rule set and emits non-authoritative problem signals."""

    def __init__(self, rules_file: Path = DEFAULT_RULES_FILE) -> None:
        self.rules_file = rules_file
        self.rule_set = AcademicRuleSet.model_validate(
            json.loads(rules_file.read_text(encoding="utf-8"))
        )

    def evaluate(self, indicators: IndicatorSet) -> list[Finding]:
        rules = sorted(
            (rule for rule in self.rule_set.rules if rule.enabled),
            key=lambda rule: (rule.priority, rule.rule_id),
        )
        return [
            self._evaluate_rule(index, rule, indicators)
            for index, rule in enumerate(rules, 1)
        ]

    def _evaluate_rule(
        self,
        index: int,
        rule: AcademicRule,
        indicators: IndicatorSet,
    ) -> Finding:
        value = getattr(indicators, rule.field)
        if value is None:
            status, evidence, missing = "unknown", [], [rule.field]
            conclusion = f"缺少 {rule.field}，无法判断该学业问题信号"
            severity = "info"
        elif self._hit(float(value), rule.operator, rule.threshold):
            status, evidence, missing = "hit", [f"{rule.field}={value}"], []
            conclusion, severity = rule.hit_text, rule.severity
        else:
            status, evidence, missing = "miss", [f"{rule.field}={value}"], []
            conclusion, severity = "未命中该项学业问题信号规则", "info"
        return Finding(
            finding_id=f"signal_{index:03d}",
            type=rule.signal_type,
            classification="academic_problem_signal",
            rule_id=rule.rule_id,
            rule_version=rule.version,
            ruleset_version=self.rule_set.version,
            status=status,
            severity=severity,
            priority=rule.priority,
            conclusion=conclusion,
            actual_value=value,
            threshold=f"{rule.operator} {rule.threshold:g}",
            evidence=evidence,
            source="xuehai_configurable_rule_engine",
            missing_facts=missing,
            requires_human_review=True,
        )

    @staticmethod
    def _hit(value: float, operator: str, threshold: float) -> bool:
        operations = {
            ">=": lambda: value >= threshold,
            ">": lambda: value > threshold,
            "<=": lambda: value <= threshold,
            "<": lambda: value < threshold,
            "==": lambda: value == threshold,
        }
        return operations[operator]()


def identify_findings(indicators: IndicatorSet) -> list[Finding]:
    """Compatibility interface for callers that do not inject the engine yet."""

    return ConfigurableAcademicSignalEngine().evaluate(indicators)
