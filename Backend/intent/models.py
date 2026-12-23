from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from ..campus_queries import ProfileView
from .screening import ScreenFocus

BusinessIntent = Literal[
    "student_lookup", "policy_lookup", "academic_review", "warning_lookup",
    "academic_risk", "career_advice", "todo_lookup", "rewrite_reply",
]
ConversationIntent = Literal["small_talk", "product_help", "general_qa", "writing_assist", "unclear"]
CONVERSATION_INTENTS = frozenset(get_args(ConversationIntent))
Intent = Literal[BusinessIntent, ConversationIntent]
Target = Literal["data_engine", "wendian", "xuehai", "fenghuo", "pengcheng", "changfeng"]
KnownField = Literal[
    "student_name", "enroll_year", "major", "policy_topic", "time_range",
    "todo_status", "todo_type", "risk_type", "reply_message_id", "academic_focus",
]
RequiredInput = Literal[
    "student_name", "policy_topic", "policy_scope", "reply_reference", "intent", "roster_scope", "query_fields",
]
OptionKey = Literal[BusinessIntent, "roster", "student_id"]
ClarificationKind = Literal["confirmation", "single_choice", "open"]
Relation = Literal[
    "new_task", "continuation", "supplement", "confirmation", "selection", "correction", "negation",
    "subject_switch", "topic_switch", "history_reference", "restoration", "cancellation",
]
ModelContext = dict[str, object]
RoutingVersion = Literal["v1", "v2"]
RuleState = Literal["complete", "partial", "ambiguous", "unmatched"]
RecognitionIssue = Literal["model_unavailable", "invalid_candidate", "unsupported", "unresolved", "conflict"]
AcademicMetric = Literal["绩点", "平均分", "已获学分", "缺勤次数"]
Operation = Literal["query", "list", "assess", "recommend", "rewrite"]
QueryScope = Literal[
    "named_student", "current_student", "my_students", "previous_group",
    "current_user", "current_session", "unspecified",
]
OutputField = Literal[
    "student_name", "class_name", "major", "student_id", "phone", "email", "profile",
    "average_score", "gpa", "earned_credits", "absences", "academic_record", "graduation_gap",
    "policy", "risk", "warnings", "recommendations", "todos", "rewritten_reply",
]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class QuerySpec(Contract):
    """V2 read semantics. These are field names, never identifiers or field values."""
    operation: Operation
    scope: QueryScope
    requested_fields: tuple[OutputField, ...] = Field(min_length=1, max_length=6)
    exclusions: tuple[OutputField, ...] = Field(default=(), max_length=6)

    @model_validator(mode="after")
    def distinct_fields(self) -> "QuerySpec":
        fields = self.requested_fields + self.exclusions
        if len(fields) != len(set(fields)):
            raise ValueError("查询字段重复或与排除字段冲突")
        return self


class QueryProposal(QuerySpec):
    # Kept on the model candidate only. Never persist quoted text in the task index.
    evidence: str = Field(min_length=1, max_length=4000)
    filters: tuple[str, ...] = Field(default=(), max_length=8)


class HistoryQuery(Contract):
    """Server-selected question lookup in the current session only."""
    position: int | None = Field(default=None, ge=-1, le=9999)
    recent: int | None = Field(default=None, ge=1, le=99)
    first: int | None = Field(default=None, ge=1, le=99)
    topic: Literal["学业", "就业", "预警", "毕业", "学生信息", "待办"] | None = None

    @model_validator(mode="after")
    def one_selector(self) -> "HistoryQuery":
        if self.position == 0 or sum(v is not None for v in (self.position, self.first, self.recent, self.topic)) > 1:
            raise ValueError("历史查询仅接受一个有效范围")
        return self


class SessionQuery(Contract):
    """An explicit same-session operation. Never a model or client parameter."""
    operation: Literal["summary", "pending", "subjects", "tasks", "answer", "rewrite", "restore", "question"]
    brief: bool = False
    turn: int | None = Field(default=None, ge=-1, le=9999)
    topic: BusinessIntent | None = None
    name: str | None = None
    period: Literal["本学期", "上学期", "下学期"] | None = None
    metric: AcademicMetric | None = None

    @model_validator(mode="after")
    def check_scope(self) -> "SessionQuery":
        if self.turn == 0 or (self.operation in {"answer", "rewrite", "question"} and self.turn is None):
            raise ValueError("请指定有效轮次")
        if self.operation == "restore" and not (self.turn or self.name or self.topic):
            raise ValueError("恢复话题需要明确的来源")
        if self.brief and self.operation != "rewrite":
            raise ValueError("只有改写任务支持精简格式")
        return self


AnalysisDomain = Literal["academic_review", "academic_risk", "career_advice", "warning_lookup"]


class SynthesisQuery(Contract):
    """Only the audited current sentence can request a new advisory result."""
    purpose: Literal["support", "conversation", "comparison", "checklist", "advice"]
    names: tuple[str, ...] = Field(default=(), max_length=2)
    domains: tuple[AnalysisDomain, ...] = Field(default=(), max_length=4)
    risk_type: Literal["graduation_delay"] | None = None

    @model_validator(mode="after")
    def scope(self) -> "SynthesisQuery":
        if self.names and len(self.names) != (2 if self.purpose == "comparison" else 1):
            raise ValueError("讨论人数与目标不符")
        if len(set(self.names)) != len(self.names) or len(set(self.domains)) != len(self.domains):
            raise ValueError("重复对象或话题")
        if self.risk_type and "academic_risk" not in self.domains:
            raise ValueError("仅风险话题可指定研判范围")
        return self


class IntentTask(Contract):
    id: str
    # Session operations are not available to Candidate or the model catalogue.
    intent: Literal[Intent, "history_lookup", "session_summary", "context_synthesis"]
    target: Target
    known_fields: dict[KnownField, str] = Field(default_factory=dict)
    data_requirements: list[str] = Field(default_factory=list)
    missing_fields: list[RequiredInput] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    subject_ref: str | None = None
    # Optional for V1 snapshots. Only the server maps a validated query to an execution view.
    query: QuerySpec | None = None
    profile_view: ProfileView | None = None
    roster_scope: Literal["own", "previous"] | None = None
    # Not a Candidate field. The model and template hints cannot grant roster access.
    screen_focus: ScreenFocus | None = None
    screen_page: int = Field(default=1, ge=1, le=99)
    # Set by the server only when an anaphoric task shares a still missing student.
    pending_subject_from: str | None = None
    resume_task_id: str | None = None
    changed_fields: list[KnownField] = Field(default_factory=list)
    history_query: HistoryQuery | None = None
    session_query: SessionQuery | None = None
    synthesis: SynthesisQuery | None = None
    memory_id: str | None = None
    metric: AcademicMetric | None = None
    source_turn_id: str | None = None


class IntentChoice(Contract):
    options: list[BusinessIntent] = Field(min_length=2, max_length=3)
    student_name: str | None = None
    # Server-only slots for the original alternatives, never part of the semantic projection.
    option_fields: dict[BusinessIntent, dict[KnownField, str]] = Field(default_factory=dict)
    academic_metric: AcademicMetric | None = None


class PendingClarification(Contract):
    """A server-authored question. Its options are keys, never executable model arguments."""
    kind: ClarificationKind
    topic: BusinessIntent | None = None
    scope: QueryScope | None = None
    confirmed_fields: tuple[OutputField, ...] = Field(default=(), max_length=6)
    missing_fields: tuple[RequiredInput, ...] = Field(min_length=1, max_length=8)
    options: tuple[OptionKey, ...] = Field(default=(), max_length=3)

    @model_validator(mode="after")
    def check_options(self) -> "PendingClarification":
        if (len(set(self.options)) != len(self.options)
                or (self.kind == "confirmation" and len(self.options) != 1)
                or (self.kind == "single_choice" and len(self.options) < 2)
                or (self.kind == "open" and self.options)):
            raise ValueError("澄清方式与选项数量不一致")
        return self


class ActiveTask(Contract):
    topic: BusinessIntent
    query: QuerySpec
    status: Literal["completed", "partial"]


class SemanticContext(Contract):
    """Only literal categories, booleans and field names may cross the model boundary."""
    active_topic: BusinessIntent | None = None
    previous_operation: Operation | None = None
    previous_scope: QueryScope | None = None
    previous_fields: tuple[OutputField, ...] = Field(default=(), max_length=6)
    task_status: Literal["completed", "partial", "awaiting_clarification"] | None = None
    has_verified_previous_group: bool = Field(default=False, strict=True)
    has_pending_task: bool = Field(default=False, strict=True)
    pending_fields: tuple[RequiredInput, ...] = Field(default=(), max_length=8)
    clarification_type: ClarificationKind | None = None
    clarification_options: tuple[OptionKey, ...] = Field(default=(), max_length=3)


class IntentSnapshot(Contract):
    source_turn_id: str | None = None
    # Server-only pointer. A field clarification cannot rebind after eviction.
    pending_group_turn_id: str | None = None
    subject_ref: str | None = None
    pending_tasks: list[IntentTask] = Field(default_factory=list)
    pending_choice: IntentChoice | None = None
    pending_choice_id: str | None = None
    pending_clarification: PendingClarification | None = None
    active_task: ActiveTask | None = None
    last_policy: IntentTask | None = None
    last_student_task: IntentTask | None = None
    reply_message_id: str | None = None


class IntentRequest(Contract):
    routing_version: RoutingVersion = "v2"
    request_id: str = Field(min_length=1)
    approved_message: str = Field(min_length=1, max_length=4000)
    session_snapshot: IntentSnapshot = Field(default_factory=IntentSnapshot)
    # Only the immediately preceding reauthorized turn can supply this hint.
    roster_context: Literal["listed", "pending"] | None = None
    template_hint: str | None = None


class Clarification(Contract):
    question: str = Field(min_length=1)
    task_ids: list[str] = Field(default_factory=list)
    missing_fields: list[RequiredInput]
    choice: IntentChoice | None = None
    pending: PendingClarification | None = None
    repeat: bool = False


class IntentResult(Contract):
    rule_state: RuleState = "complete"
    issue: RecognitionIssue | None = None
    status: Literal["matched", "clarify_intent", "out_of_scope", "unavailable"]
    path: Literal["session", "rules", "model", "rules_and_model"]
    tasks: list[IntentTask] = Field(default_factory=list)
    clarification: Clarification | None = None
    unrecognized_parts: int = 0
    context_relation: Relation = "new_task"

    @model_validator(mode="after")
    def check_tasks(self) -> "IntentResult":
        seen: set[str] = set()
        for task in self.tasks:
            if task.intent == "context_synthesis" or task.synthesis is not None:
                if (not task.synthesis or len(self.tasks) != 1 or self.path != "rules"
                        or self.clarification or self.unrecognized_parts or task != IntentTask(
                            id=task.id, intent="context_synthesis", target="changfeng", synthesis=task.synthesis)):
                    raise ValueError("综合分析只允许服务端识别的独立请求")
            elif task.intent == "session_summary" or task.session_query is not None:
                query = task.session_query
                expected = "session_summary" if query and query.operation in {"summary", "pending"} else "history_lookup"
                if (not query or len(self.tasks) != 1 or self.path not in {"rules", "model"} or self.clarification
                        or (self.path == "model" and query not in [
                            SessionQuery(operation="summary"), SessionQuery(operation="pending"),
                        ])
                        or self.unrecognized_parts or task != IntentTask(
                            id=task.id, intent=expected, target="changfeng", session_query=query)):
                    raise ValueError("会话操作仅允许服务端独立处理")
            elif (task.intent == "history_lookup" or task.history_query is not None) and (
                len(self.tasks) != 1 or self.path not in {"rules", "model"} or task.history_query is None
                or self.clarification or self.unrecognized_parts
                or (self.path == "model" and task.history_query != HistoryQuery())
                or task != IntentTask(id=task.id, intent="history_lookup", target="changfeng",
                                      history_query=task.history_query)
            ):
                raise ValueError("历史查询只允许服务端独立处理")
            if task.id in seen or not seen.issuperset(task.depends_on):
                raise ValueError("任务标识重复或前置任务无效")
            if task.intent in CONVERSATION_INTENTS and (
                len(self.tasks) != 1 or task.target != "changfeng" or task.known_fields
                or task.depends_on or task.subject_ref or task.data_requirements or task.profile_view
                or task.roster_scope or task.screen_focus or task.query or self.unrecognized_parts
            ):
                raise ValueError("非业务对话必须独立处理，不能携带业务数据或依赖")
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
    query: QueryProposal | None = None
    use_subject: bool = Field(default=False, strict=True)
    depends_on: list[StrictInt] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def business_only(self) -> "Candidate":
        if self.query and self.intent in CONVERSATION_INTENTS:
            raise ValueError("非业务候选不能指定查询")
        return self


class ContextDecision(Contract):
    relation: Literal["confirmation", "selection", "cancellation", "negation"]
    option: OptionKey | None = None
    evidence: str = Field(min_length=1, max_length=4000)

    @model_validator(mode="after")
    def check_option(self) -> "ContextDecision":
        if (self.relation == "selection") != (self.option is not None):
            raise ValueError("仅选择回复可指定一个选项")
        return self


class SessionProposal(Contract):
    """Suggest a read-only operation. All selection and authorization remain server-side."""
    operation: Literal["questions", "summary", "pending"]
    evidence: str = Field(min_length=1, max_length=4000)


class ModelResult(Contract):
    status: Literal["matched", "clarify_intent", "out_of_scope", "own_roster", "context", "session"]
    session: SessionProposal | None = None
    decision: ContextDecision | None = None
    tasks: list[Candidate] = Field(default_factory=list, max_length=5)
    options: list[BusinessIntent] = Field(default_factory=list, max_length=3)
    student_name: str | None = None

    @model_validator(mode="after")
    def check_status(self) -> "ModelResult":
        if (self.status == "session") != (self.session is not None):
            raise ValueError("会话建议与候选状态不一致")
        if (self.status == "context") != (self.decision is not None):
            raise ValueError("上下文决策与候选状态不一致")
        if (self.status == "matched") != bool(self.tasks):
            raise ValueError("模型候选状态与任务不一致")
        if self.status == "clarify_intent":
            if len(set(self.options)) < 2 or len(set(self.options)) != len(self.options):
                raise ValueError("歧义需要不同的候选意图")
        elif self.options or self.student_name is not None:
            raise ValueError("非歧义结果不能携带澄清选项")
        return self
