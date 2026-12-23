from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

Decision = Literal["hit", "miss", "insufficient_data"]
WarningLevel = Literal["low", "medium", "high", "critical"]


class WarningRule(BaseModel):
    rule_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    source_document: str = Field(min_length=1)
    source_locator: str = Field(min_length=1)
    terms: list[str] | None = Field(default=None, min_length=1)
    field: str = Field(min_length=1)
    operator: Literal[">=", ">", "<=", "<", "=="]
    threshold: FiniteFloat
    warning_level: WarningLevel


class RuleDecision(BaseModel):
    rule: WarningRule
    status: Decision
    actual_value: FiniteFloat | None
    is_lower_bound: bool = False


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    outcome: Literal["confirmed", "rejected"]
    note: str = Field(default="", max_length=2000)



class WarningReviewRequest(ReviewInput):
    counselor_id: str = Field(min_length=1)
