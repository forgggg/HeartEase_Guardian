"""V1 transport contracts. No persistence or database dependencies."""
from datetime import datetime
import operator
from app.schemas.requests import AcademicTerm
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat, model_validator

Id = Annotated[str, Field(min_length=1, max_length=96, pattern=r"^[a-zA-Z0-9_.:-]+$")]
Level = Literal["low", "medium", "high", "critical"]
State = Literal["pending", "in_progress", "done", "cancelled"]
Source = Literal["pengcheng", "wendian"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)


class DecisionFact(Contract):
    rule_id: Id
    rule_version: Id = Field(max_length=64)
    field_code: Id = Field(max_length=80)
    comparator: Literal[">=", ">", "==", "<", "<="]
    threshold_value: FiniteFloat = Field(strict=True)
    actual_value: FiniteFloat | None = Field(default=None, strict=True)
    decision: Literal["hit", "miss", "insufficient_data"]
    evidence_refs: tuple[Annotated[str, Field(min_length=1, max_length=255)], ...] = Field(default=(), max_length=32)

    @model_validator(mode="after")
    def verify_comparison(self):
        if self.decision == "insufficient_data":
            return self
        compare = {">=": operator.ge, ">": operator.gt, "==": operator.eq, "<": operator.lt, "<=": operator.le}
        if self.actual_value is None or compare[self.comparator](self.actual_value, self.threshold_value) != (self.decision == "hit"):
            raise ValueError("判定结果与指标、阈值不一致")
        return self


class Verdict(Contract):
    request_id: Id = Field(max_length=64)
    student_id: Id = Field(max_length=32)
    term: AcademicTerm
    warning_type: Literal["academic_risk", "employment_risk"]
    checked_by: Source
    warning_level: Literal["none", "low", "medium", "high", "critical", "unknown"]
    status: Literal["hit", "miss", "insufficient_data", "unavailable", "skipped"]
    triggered: bool | None = Field(strict=True)
    reason: str = Field(min_length=1, max_length=1000)
    requires_human_review: Literal[True] = True
    ruleset_id: Id = Field(max_length=80)
    ruleset_version: Id = Field(max_length=64)
    facts: tuple[DecisionFact, ...] = Field(default=(), max_length=100)

    @model_validator(mode="after")
    def consistent(self):
        if self.checked_by == "pengcheng" and self.warning_type != "employment_risk":
            raise ValueError("鹏程只提交就业研判")
        if self.triggered is not {"hit": True, "miss": False}.get(self.status):
            raise ValueError("触发标志与判定不符")
        if len({f.rule_id for f in self.facts}) != len(self.facts):
            raise ValueError("重复规则")
        hits = [f for f in self.facts if f.decision == "hit"]
        if self.status == "miss" and (not self.facts or any(f.decision != "miss" for f in self.facts)):
            raise ValueError("未命中结果中存在未确认的条件")
        if self.status == "hit":
            if self.warning_level in ("none", "unknown") or not hits or any(
                f.actual_value is None or not any(ref.strip() for ref in f.evidence_refs) for f in hits
            ):
                raise ValueError("命中必须有等级、实测值和证据")
        elif hits or self.warning_level != ("none" if self.status == "miss" else "unknown"):
            raise ValueError("判定和风险等级不一致")
        return self


class Review(Contract):
    record_id: Id
    counselor_id: Id
    outcome: Literal["confirmed", "rejected"]
    reviewed_at: datetime
    note_cipher: bytes | None = Field(default=None, exclude=True)


class WorkTask(Contract):
    task_id: Id
    student_id: Id
    record_id: Id
    assignee_id: Id
    source_ref: str
    task_type: str
    title: str
    status: State = "pending"
    due_at: AwareDatetime | None = None
    created_at: AwareDatetime
    completed_at: AwareDatetime | None = None
    revision: int = 1


class Action(Contract):
    revision: int = Field(ge=1, strict=True)
    action_code: Literal["claim", "assign", "schedule", "talk", "follow_up", "complete", "cancel", "release"]
    assignee_id: Id | None = Field(default=None, max_length=64)
    due_at: AwareDatetime | None = None
    next_due_at: AwareDatetime | None = None
    outcome_code: Id | None = Field(default=None, max_length=48)
    evidence_ref: str | None = Field(default=None, max_length=255, pattern=r"^[a-zA-Z0-9_.:/-]+$")

    @model_validator(mode="after")
    def appropriate_fields(self):
        if self.action_code == "release" and not self.evidence_ref:
            raise ValueError("解除前请提供复评依据")
        for date in (self.due_at, self.next_due_at):
            if date and not 1900 <= date.year <= 9998:
                raise ValueError("期限超出支持范围")
        if (self.action_code == "assign") != (self.assignee_id is not None):
            raise ValueError("分派时指定负责人")
        if (self.action_code == "schedule") != ("due_at" in self.model_fields_set):
            raise ValueError("设置期限时提供 due_at，可传 null 清除")
        if self.next_due_at and self.action_code not in ("talk", "follow_up"):
            raise ValueError("仅谈话或跟进可以计划回访")
        return self


class Followup(Contract):
    followup_id: int
    task_id: Id
    actor_id: Id
    action_code: str
    occurred_at: AwareDatetime
    next_due_at: AwareDatetime | None = None
    outcome_code: str | None = None
    evidence_ref: str | None = None
