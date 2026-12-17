from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, JsonValue, model_validator

from ..intent.models import IntentSnapshot
from ..moderation.review import Reason
from ..progress import StepUpdate

TurnStatus = Literal[
    "answered", "needs_info", "revise", "blocked", "out_of_scope",
    "denied", "no_evidence", "partial", "unavailable",
]
ProgressStage = Literal[
    "input_review", "recognize_intent", "query_academic", "query_career",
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


class ApprovedReply(BaseModel):
    message_id: str
    text: str = Field(min_length=1)
    citations: list[Citation] = Field(default_factory=list)


class PendingTask(BaseModel):
    task_id: str
    intent: str
    missing_fields: list[str]
    known_fields: dict[str, JsonValue] = Field(default_factory=dict)


class SessionState(BaseModel):
    subject_ref: str | None = None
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
    review_reason: Reason | None = None
    protected_subject_refs: list[str] = Field(
        default_factory=list, validation_alias=AliasChoices("protected_subject_refs", "academic_subject_refs"),
    )
    business_notice: Literal["academic_unavailable", "career_unavailable"] | None = None
    processing_steps: list[StepUpdate] = Field(default_factory=list)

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
    message: str | None = None
    protected_subject_refs: list[str] = Field(default_factory=list, exclude=True)


class ChatHistory(SessionCreated):
    items: list[HistoryItem]
