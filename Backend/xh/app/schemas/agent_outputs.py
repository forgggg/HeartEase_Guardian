from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.responses import (
    Finding,
    IndicatorSet,
    PossibleCause,
    Recommendation,
    RegulationResult,
    StudentInfo,
    WarningResult,
)


class CoordinationResult(BaseModel):
    """主智能体对一次明确学业任务的受限调度计划。"""

    student_id: str
    term: str
    required_data: list[Literal["grades", "attendance", "credits"]]
    query_regulations: bool
    run_warning_detection: bool
    max_suggestions: int = Field(ge=1, le=3)


class AcademicTrend(BaseModel):
    metric: str
    current_value: float | None
    previous_value: float | None
    historical_baseline: float | None = None
    weighted_value: float | None = None
    change: float | None
    direction: Literal["up", "down", "stable", "unknown"]
    periods_used: int = 0
    decay_factor: float = 0.6


class CourseFact(BaseModel):
    course_id: str
    course_name: str
    course_type: str
    credits: float | None = None
    score: float | None
    passed: bool | None
    absence_count: int | None = None
    remedial_status: str | None = None
    retake_count: int = 0


class AcademicProfile(BaseModel):
    """画像智能体输出；只描述事实、指标、趋势和数据完整性。"""

    student: StudentInfo
    term: str
    indicators: IndicatorSet
    trends: list[AcademicTrend]
    course_facts: list[CourseFact]
    missing_fields: list[str]
    missing_periods: list[str] = Field(default_factory=list)
    completeness_status: Literal["complete", "partial", "unavailable"]
    sources: list[str]
    data_as_of: str
    source_kind: Literal["mock", "excel", "mysql"]
    source_trust: int = Field(ge=0, le=2)
    source_fingerprint: str
    profile_version: str = "academic-profile-v1"
    generated_at: datetime


class AcademicProfileHistorySummary(BaseModel):
    student_id: str
    term: str
    indicators: IndicatorSet
    trends: list[AcademicTrend]
    completeness_status: Literal["complete", "partial", "unavailable"]
    source_kind: Literal["mock", "excel", "mysql"]
    source_trust: int
    source_fingerprint: str
    profile_version: str
    generated_at: datetime
    archived_at: datetime


class AssessmentContext(BaseModel):
    """研判智能体可见的画像、确定性问题及外部模块结果。"""

    requirement: str
    profile: AcademicProfile
    deterministic_findings: list[Finding]
    regulations: list[RegulationResult]
    warning: WarningResult
    max_suggestions: int = Field(ge=1, le=3)


class AssessmentConclusion(BaseModel):
    finding_id: str
    conclusion: str
    severity: Literal["info", "low", "medium", "high", "critical"]
    evidence: list[str]
    priority: int = Field(default=3, ge=1, le=5)


class AcademicAssessment(BaseModel):
    """研判智能体输出；不得修改画像、制度或烽火结果。"""

    summary: str
    risk_level: Literal["info", "low", "medium", "high", "critical"]
    conclusions: list[AssessmentConclusion]
    possible_causes: list[PossibleCause]
    questions_to_verify: list[str]
    recommendations: list[Recommendation] = Field(max_length=3)
