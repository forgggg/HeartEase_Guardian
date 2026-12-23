from typing import Literal

from pydantic import BaseModel, Field, computed_field

from .fenghuo import RuleDecision

Status = Literal["completed", "partial", "failed"]
FindingStatus = Literal["hit", "miss", "unknown"]
Severity = Literal["info", "low", "medium", "high", "critical"]


class StudentInfo(BaseModel):
    student_id: str
    name: str
    major: str
    grade: str
    class_name: str
    status: str = ""


class IndicatorSet(BaseModel):
    average_score: float | None
    previous_average_score: float | None
    average_score_change: float | None
    failed_course_count: int | None
    failed_course_lower_bound: int | None = Field(default=None, strict=True, ge=1)
    core_failed_course_count: int | None
    absence_count: int | None
    late_count: int | None
    earned_credits: float | None
    expected_credits: float | None
    credit_gap: float | None
    credit_completion_rate: float | None
    remedial_course_count: int | None
    retake_course_count: int | None
    gpa: float | None = None
    rank: str | None = None
    cet4_score: int | None = None
    cet6_score: int | None = None


class DataSnapshot(BaseModel):
    term: str
    as_of: str
    indicators: IndicatorSet
    missing_fields: list[str]
    sources: list[str]
    calculation_version: str = "academic-indicators-v1"


class Finding(BaseModel):
    finding_id: str
    type: str
    rule_id: str
    rule_version: str
    classification: Literal["academic_problem_signal"] = "academic_problem_signal"
    ruleset_version: str = "legacy"
    priority: int = Field(default=3, ge=1, le=5)
    requires_human_review: bool = True
    status: FindingStatus
    severity: Severity
    conclusion: str
    actual_value: float | int | None
    threshold: str
    evidence: list[str]
    source: str
    missing_facts: list[str]


class RegulationResult(BaseModel):
    rule_id: str
    title: str
    content_summary: str
    source_document: str
    version: str
    effective_date: str
    applicability: str
    source_locator: str


class PossibleCause(BaseModel):
    hypothesis: str
    needs_verification: bool = True
    basis: str


class Analysis(BaseModel):
    summary: str
    risk_level: Severity
    possible_causes: list[PossibleCause]
    questions_to_verify: list[str]


class WarningResult(BaseModel):
    checked_by: str = "fenghuo"
    triggered: bool | None
    warning_level: Literal["none", "low", "medium", "high", "critical", "unknown"]
    warning_type: str
    triggered_rules: list[str]
    reason: str
    requires_human_review: bool = True
    status: Literal["hit", "miss", "insufficient_data", "unavailable", "skipped"] | None = None
    record_id: str | None = None
    ruleset_version: str | None = None
    rule_decisions: list[RuleDecision] = Field(default_factory=list)

    @classmethod
    def unavailable(cls) -> "WarningResult":
        return cls(
            status="unavailable", triggered=None, warning_level="unknown", warning_type="academic_risk",
            triggered_rules=[], reason="烽火预警检测不可用",
        )


class FollowUpPlan(BaseModel):
    days_after_review: int = Field(ge=1)
    goal: str


class Recommendation(BaseModel):
    priority: int = Field(ge=1, le=3)
    action: str
    reason: str
    related_evidence: list[str]
    follow_up: FollowUpPlan | None = None


class Collaboration(BaseModel):
    needed: bool = False
    target_agent: str | None = None
    reason: str | None = None


class AcademicWarningReport(BaseModel):
    warning: WarningResult

    @computed_field
    @property
    def warning_summary(self) -> str:
        warning = self.warning
        if warning.triggered is not True:
            return warning.reason
        level = {"low": "低", "medium": "中", "high": "高", "critical": "严重"}.get(warning.warning_level)
        heading = f"{level}级学业预警" if level else "学业预警"
        if warning.requires_human_review:
            heading += "，待辅导员复核"
        labels = {"absence_count": ("累计缺勤", "次"), "failed_course_count": ("未通过课程", "门")}
        evidence = []
        for decision in warning.rule_decisions:
            if decision.status == "hit" and decision.actual_value is not None:
                rule = decision.rule
                label, unit = labels.get(rule.field, (rule.field, ""))
                qualifier = "至少 " if decision.is_lower_bound else ""
                evidence.append(f"{label} {qualifier}{decision.actual_value:g}{unit}，命中条件 {rule.operator} {rule.threshold:g}{unit}")
        return f"{heading}。{'。'.join(evidence or [warning.reason])}。"


class AcademicAnalyzeResponse(AcademicWarningReport):
    request_id: str
    assessment_id: str
    status: Status
    student: StudentInfo
    data_snapshot: DataSnapshot
    findings: list[Finding]
    regulation_results: list[RegulationResult]
    analysis: Analysis
    recommendations: list[Recommendation] = Field(max_length=3)
    collaboration: Collaboration = Field(default_factory=Collaboration)
    degradation_reasons: list[str] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    service: str = "xuehai-academic"
    version: str = "0.1.0"
