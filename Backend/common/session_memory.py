"""Private, versioned session projections. No conversation text, model prompts or delivery fields."""
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..intent.models import AnalysisDomain, BusinessIntent, IntentTask, PendingClarification, SynthesisQuery

TaskState = Literal["pending", "completed", "partial", "no_evidence", "cancelled", "superseded"]
FactType = Literal["user_statement", "verified_fact", "agent_analysis", "unverified_item"]


class FactRef(BaseModel):
    """A pointer into the same authorized turn. A reference never proves current validity."""
    kind: FactType
    source: str
    citation: int | None = None
    version: str | None = None
    as_of: str | None = None
    validity: Literal["requires_recheck"] = "requires_recheck"


class TaskDigest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    local_id: str
    intent: BusinessIntent | Literal["unclear", "general_qa", "writing_assist", "product_help"]
    status: TaskState
    subjects: list[str] = Field(default_factory=list)
    # A user-supplied lookup label, only indexed together with a verified subject.
    mention: str | None = None
    scope: str | None = None
    missing: list[str] = Field(default_factory=list)
    clarification: PendingClarification | None = None
    evidence: list[FactRef] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    replaces: str | None = None


class TaskDelta(BaseModel):
    digest: TaskDigest
    # Only independent, re-executable student queries or a pending request for a name.
    resume: IntentTask | None = None


class SegmentEntry(BaseModel):
    segment: int
    turn: int
    source_id: str
    tasks: list[TaskDigest]


class AnalysisMarker(BaseModel):
    """Short-lived freshness baseline for one domain, never a cached answer."""
    as_of: str | None = None
    version: str | None = None
    risk_type: Literal["graduation_delay"] | None = None


@dataclass(frozen=True)
class AnalysisScope:
    query: SynthesisQuery
    active: str | None
    recent: dict[AnalysisDomain, AnalysisMarker]


@dataclass(frozen=True)
class AnalysisRead:
    task: IntentTask
    turn: int | None
    prior_version: str | None
    prior_date: str | None


@dataclass(frozen=True)
class CasePlan:
    subject: str
    label: str
    reads: tuple[AnalysisRead, ...]
    gaps: tuple[str, ...] = ()


@dataclass(frozen=True)
class SynthesisPlan:
    cases: tuple[CasePlan, ...]
    sources: tuple[str, ...]
    pending: tuple[str, ...] = ()
