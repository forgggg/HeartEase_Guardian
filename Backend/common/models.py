"""Shared chat contract for the API, session store and business handlers."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from ..campus_queries import ProfileView
from ..intent.conversation import CapabilityGap
from ..intent.models import AnalysisDomain, HistoryQuery, IntentResult, IntentSnapshot, SessionQuery, SynthesisQuery
from ..moderation.review import Reason
from ..progress import StepUpdate
from .identity import Principal
from .session_memory import AnalysisMarker, SynthesisPlan, TaskDelta

# Narrow fields can be delivered live without exposing them to the conversation model.
DeliveryView = Literal[ProfileView, "class_name", "major", "class_major"]

TurnStatus = Literal[
    "answered", "needs_info", "revise", "blocked", "out_of_scope",
    "denied", "no_evidence", "partial", "unavailable",
]
ProgressStage = Literal[
    "input_review", "recognize_intent", "query_academic", "query_career",
    "query_warnings", "check_signals", "check_plan", "assess_graduation", "compare_terms", "check_retake",
    "screen_roster", "query_history", "summarize_session", "restore_topic",
    "select_evidence", "refresh_evidence", "compose_analysis",
    "query_academic_and_career", "handle_task", "compose_reply", "output_review",
]


class SendMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    client_message_id: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=4000)
    template_hint: str | None = Field(default=None, min_length=1, max_length=128)


class Citation(BaseModel):
    type: str
    title: str
    version: str | None = None
    locator: str | None = None
    source_ref: str
    quote: str | None = None


class ApprovedReply(BaseModel):
    message_id: str
    text: str = Field(min_length=1)
    citations: list[Citation] = Field(default_factory=list)

    @field_validator("text")
    @classmethod
    def respectful_address(cls, text: str) -> str:
        # Apply before output review and when reloading older replies. Leave the
        # original user message and quoted source fields intact.
        return text.replace("你们", "各位").replace("你", "您")


class PendingTask(BaseModel):
    task_id: str
    intent: str
    missing_fields: list[str]
    known_fields: dict[str, JsonValue] = Field(default_factory=dict)


class SessionState(BaseModel):
    subject_ref: str | None = None
    analysis: dict[AnalysisDomain, AnalysisMarker] = Field(default_factory=dict)
    known_fields: dict[str, JsonValue] = Field(default_factory=dict)
    pending_tasks: list[PendingTask] = Field(default_factory=list)
    intent_snapshot: IntentSnapshot | None = None


class PublishedTurn(BaseModel):
    """The chat pipeline persists this result after review."""

    status: TurnStatus
    approved_message: str | None = None
    reply: ApprovedReply | None = None
    missing_fields: list[str] = Field(default_factory=list)
    session_update: SessionState | None = None
    task_updates: list[TaskDelta] = Field(default_factory=list, exclude=True)
    # Only the server produces these markers. A recap cannot be a source for another recap.
    memory_kind: Literal["task", "courtesy", "history", "boundary", "synthesis"] = "task"
    memory_sources: list[str] = Field(default_factory=list, max_length=50)
    review_reason: Reason | None = None
    # This marker is persisted, never the contact values themselves.
    profile_view: DeliveryView | None = None
    roster_scope: Literal["own", "previous"] | None = None
    roster_screen: bool = False
    screen_labels: list[str] = Field(default_factory=list, exclude=True)
    # Server-only revision. Prevent old work from resurfacing after regrant or batch changes.
    grant_revision: int | None = None
    protected_subject_refs: list[str] = Field(
        default_factory=list, validation_alias=AliasChoices("protected_subject_refs", "academic_subject_refs"),
    )
    business_notice: Literal[
        "academic_unavailable", "career_unavailable", "directory_unavailable", "student_services_unavailable",
        "generation_unavailable", "intent_unavailable", "intent_unconfirmed", "history_unavailable",
    ] | CapabilityGap | None = None
    processing_steps: list[StepUpdate] = Field(default_factory=list)

    def can_reference(self, source: "PublishedTurn | None") -> bool:
        # The only extra level is a historical view of a synthesis. A history
        # operation can never be its own source, directly or indirectly.
        return bool(source and source.reply and (
            source.memory_kind == "task" or self.memory_kind == "history" and source.memory_kind == "synthesis"
        ))

    @model_validator(mode="after")
    def check_publication(self) -> "PublishedTurn":
        if self.status in {"answered", "needs_info", "partial"} and self.reply is None:
            raise ValueError("该状态需要审核通过的回复")
        if self.reply and (not self.approved_message or self.status not in {
            "answered", "needs_info", "partial", "no_evidence",
        }):
            raise ValueError("该轮不能发布回复")
        if self.session_update is not None and self.reply is None:
            raise ValueError("只有已发布的回复可以更新会话状态")
        if self.memory_sources and self.memory_kind not in {"history", "boundary", "synthesis"}:
            raise ValueError("仅会话操作可引用历史任务")
        if self.memory_kind == "synthesis" and (not self.reply or not self.memory_sources):
            raise ValueError("综合分析必须关联已经核验的来源")
        if self.memory_kind == "boundary" and (
            self.status != "needs_info" or self.session_update is not None and self.session_update != SessionState()
        ):
            raise ValueError("恢复失败时清除当前指代")
        if self.memory_kind in {"courtesy", "history"} and (not self.reply or self.session_update):
            raise ValueError("礼貌回应与会话回顾不覆盖业务状态")
        if self.missing_fields and self.status != "needs_info":
            raise ValueError("待补字段只随已审核的追问返回")
        return self


class SessionCreated(BaseModel):
    session_id: str
    version: int


class TurnResult(BaseModel):
    session_id: str
    request_id: str
    client_message_id: str
    status: TurnStatus
    reply: ApprovedReply | None = None
    notice: str | None = None
    message_code: Literal["contact_context_needed"] | None = None
    missing_fields: list[str] = Field(default_factory=list)
    processing_steps: list[StepUpdate] = Field(default_factory=list)


class HistoryItem(TurnResult):
    derived: bool = Field(default=False, exclude=True)
    roster_screen: bool = Field(default=False, exclude=True)
    message: str | None = None
    profile_view: DeliveryView | None = Field(default=None, exclude=True)
    roster_scope: Literal["own", "previous"] | None = Field(default=None, exclude=True)
    protected_subject_refs: list[str] = Field(default_factory=list, exclude=True)


class ChatHistory(SessionCreated):
    items: list[HistoryItem]


@dataclass(frozen=True)
class TurnContext:
    counselor_id: str
    request_id: str
    session_id: str
    version: int
    state: SessionState
    history: list[HistoryItem]
    principal: Principal | None = None
    lookup_questions: Callable[[HistoryQuery], Awaitable[PublishedTurn]] | None = None
    context_unavailable: bool = False
    roster_context: Literal["listed", "pending"] | None = None
    session_operation: Callable[[SessionQuery], Awaitable[PublishedTurn | IntentResult]] | None = None
    prepare_synthesis: Callable[[SynthesisQuery], Awaitable[PublishedTurn | SynthesisPlan]] | None = None


TurnHandler = Callable[[SendMessage, TurnContext], Awaitable[PublishedTurn]]
CitationCheck = Callable[[str, list[Citation]], Awaitable[bool]]
