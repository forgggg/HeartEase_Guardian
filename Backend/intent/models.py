from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

Intent = Literal[
    "student_lookup", "policy_lookup", "academic_review", "warning_lookup",
    "academic_risk", "career_advice", "todo_lookup", "rewrite_reply",
]
Target = Literal["data_engine", "wendian", "xuehai", "fenghuo", "pengcheng", "changfeng"]
KnownField = Literal[
    "student_name", "enroll_year", "major", "policy_topic", "time_range",
    "todo_status", "todo_type", "risk_type", "reply_message_id", "academic_focus",
]
RequiredInput = Literal["student_name", "policy_topic", "policy_scope", "reply_reference", "intent"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class IntentTask(Contract):
    id: str
    intent: Intent
    target: Target
    known_fields: dict[KnownField, str] = Field(default_factory=dict)
    data_requirements: list[str] = Field(default_factory=list)
    missing_fields: list[RequiredInput] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    subject_ref: str | None = None
    # Set by the server only when an anaphoric task shares a still missing student.
    pending_subject_from: str | None = None
    resume_task_id: str | None = None
    changed_fields: list[KnownField] = Field(default_factory=list)


class IntentChoice(Contract):
    options: list[Intent] = Field(min_length=2, max_length=3)
    student_name: str | None = None


class IntentSnapshot(Contract):
    subject_ref: str | None = None
    pending_tasks: list[IntentTask] = Field(default_factory=list)
    pending_choice: IntentChoice | None = None
    last_policy: IntentTask | None = None
    last_student_task: IntentTask | None = None
    reply_message_id: str | None = None


class IntentRequest(Contract):
    request_id: str = Field(min_length=1)
    approved_message: str = Field(min_length=1, max_length=4000)
    session_snapshot: IntentSnapshot = Field(default_factory=IntentSnapshot)
    template_hint: str | None = None


class Clarification(Contract):
    question: str = Field(min_length=1)
    task_ids: list[str] = Field(default_factory=list)
    missing_fields: list[RequiredInput]
    choice: IntentChoice | None = None


class IntentResult(Contract):
    status: Literal["matched", "clarify_intent", "out_of_scope", "unavailable"]
    path: Literal["session", "rules", "model", "rules_and_model"]
    tasks: list[IntentTask] = Field(default_factory=list)
    clarification: Clarification | None = None
    unrecognized_parts: int = 0

    @model_validator(mode="after")
    def check_tasks(self) -> "IntentResult":
        seen: set[str] = set()
        for task in self.tasks:
            if task.id in seen or not seen.issuperset(task.depends_on):
                raise ValueError("任务标识重复或前置任务无效")
            seen.add(task.id)
        if (self.status == "matched") != bool(self.tasks):
            raise ValueError("匹配结果必须包含任务")
        if self.clarification and not seen.issuperset(self.clarification.task_ids):
            raise ValueError("追问关联了未知任务")
        return self


class Candidate(Contract):
    intent: Intent
    # Index into the unresolved clauses only. Not exposed in the executable task.
    source_part: StrictInt | None = Field(default=None, ge=0)
    fields: dict[KnownField, str] = Field(default_factory=dict)
    use_subject: bool = Field(default=False, strict=True)
    depends_on: list[StrictInt] = Field(default_factory=list, max_length=5)


class ModelResult(Contract):
    status: Literal["matched", "clarify_intent", "out_of_scope"]
    tasks: list[Candidate] = Field(default_factory=list, max_length=5)
    options: list[Intent] = Field(default_factory=list, max_length=3)
    student_name: str | None = None

    @model_validator(mode="after")
    def check_status(self) -> "ModelResult":
        if (self.status == "matched") != bool(self.tasks):
            raise ValueError("模型候选状态与任务不一致")
        if self.status == "clarify_intent":
            if len(set(self.options)) < 2 or len(set(self.options)) != len(self.options):
                raise ValueError("歧义需要不同的候选意图")
        elif self.options or self.student_name is not None:
            raise ValueError("非歧义结果不能携带澄清选项")
        return self
