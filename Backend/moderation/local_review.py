"""识别正则和词库命中，供内容安全审核使用。"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Direction = Literal["input", "output"]
RuleText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
DEFAULT_RULES = Path(__file__).with_name("local_review_rules.json")
FULLWIDTH_TO_ASCII = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
FULLWIDTH_TO_ASCII[0x3000] = 0x20


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: RuleText
    category: RuleText
    directions: list[Direction] = Field(min_length=1)


class PatternRule(Rule):
    pattern: Annotated[str, Field(min_length=1)]


class KeywordRule(Rule):
    terms: list[RuleText] = Field(min_length=1)


class Ruleset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: RuleText
    patterns: list[PatternRule]
    keywords: list[KeywordRule]

    @model_validator(mode="after")
    def check_rule_ids(self) -> "Ruleset":
        ids = [rule.id for rule in [*self.patterns, *self.keywords]]
        if len(ids) != len(set(ids)):
            raise ValueError("规则编号必须唯一")
        return self


@dataclass(frozen=True)
class Finding:
    rule_id: str
    category: str
    kind: Literal["pattern", "keyword"]
    start: int
    end: int


@dataclass(frozen=True)
class Inspection:
    ruleset_version: str
    findings: tuple[Finding, ...]


class LocalReviewDetector:
    def __init__(self, rules: Ruleset):
        self.version = rules.version
        self.patterns = [(rule, self.compile_pattern(rule)) for rule in rules.patterns]
        self.keywords = []
        for rule in rules.keywords:
            terms = sorted(set(rule.terms), key=lambda term: (-len(term), term))
            expression = "|".join(re.escape(term.translate(FULLWIDTH_TO_ASCII)) for term in terms)
            self.keywords.append((rule, re.compile(expression)))

    @classmethod
    def from_file(cls, path: Path = DEFAULT_RULES) -> "LocalReviewDetector":
        return cls(Ruleset.model_validate_json(path.read_text(encoding="utf-8")))

    @staticmethod
    def compile_pattern(rule: PatternRule) -> re.Pattern[str]:
        try:
            compiled = re.compile(rule.pattern)
        except re.error as error:
            raise ValueError(f"规则 {rule.id} 的正则格式无效") from error
        if compiled.search("") is not None:
            raise ValueError(f"规则 {rule.id} 的正则可以匹配空文本")
        return compiled

    def inspect(self, text: str, direction: Direction) -> Inspection:
        # This translation keeps offsets aligned with the input text.
        normalized = text.translate(FULLWIDTH_TO_ASCII)
        findings = []
        for kind, detectors in (("pattern", self.patterns), ("keyword", self.keywords)):
            for rule, expression in detectors:
                if direction not in rule.directions:
                    continue
                for match in expression.finditer(normalized):
                    if match.end() > match.start():
                        findings.append(Finding(rule.id, rule.category, kind, match.start(), match.end()))
        findings.sort(key=lambda item: (item.start, item.end, item.rule_id))
        return Inspection(self.version, tuple(findings))
