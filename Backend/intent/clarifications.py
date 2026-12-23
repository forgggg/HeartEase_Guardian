"""Resolve replies against one server-issued question. Never choose a student by ordinal."""
import re

from ..campus_queries import VIEW_LABELS
from .contracts import directory_task
from .directory_evidence import contact_selection, own_scope_reply
from .models import (
    Candidate,
    Clarification,
    ContextDecision,
    IntentRequest,
    IntentResult,
    OutputField,
    PendingClarification,
)
from .registry import REGISTRY
from .rules import QUESTIONS
from .semantic_context import pending_question

_YES = re.compile(r"是的?|对的?|没错|嗯嗯?|好的?|可以|就是这个|确认|行|是这个")
_NO = re.compile(r"不(?:是|对|要|用)(?:了|这个)?|否|选错了")
_ORDINAL = re.compile(
    r"(?:我|想|只|需要|要|就|请|麻烦|帮我|给我|选|看|了解|用|那)*"
    r"(?:第?(?P<n>[一二三四五六七八九1-9])|(?P<side>最后|之?[前后](?:面|边)?)(?:那一?)?)"
    r"(?:个|项|种|条|者)(?:吧|就行|选项)?"
)
_ALL = re.compile(r"(?:两个|两项|两种|这些|全部)?都(?:要|看|查|需要|想看)(?:吧|一下)?|全部")
_ROSTER_FIELD = re.compile(
    r"(?:(?:不是|不对|不要联系方式|不要电话|说错了)[，,]?)?"
    r"(?:我)?(?:只|就|改成|改为|换成|还是|想|要|看|查|给我|列出|选择)*"
    r"(?P<field>学号|学生编号|名单|姓名和班级|名字和班级)(?:吧|就行|即可)?"
)
_SCOPE_FIELDS = {
    read.outputs: read.view for read in REGISTRY["student_lookup"].reads
    if read.operation == "list" and "previous_group" in read.scopes
    and read.view in {"student_id", "phone", "email", "contacts"}
}
# Model suggestions can resolve paraphrases of offered options only in a bounded reply.
_CHOICE_HINTS = {
    "roster": r"名字|人名|姓名|班级|名单|名册", "student_id": r"学号|学生编号|编号",
    "academic_review": r"学业|成绩|学习|课程|学分", "career_advice": r"就业|找工作|求职|职业",
    "academic_risk": r"风险|延毕", "warning_lookup": "预警",
    "policy_lookup": r"政策|要求|制度|规定", "student_lookup": r"基本信息|基本情况",
}


def roster_prompt(
    kind: str, *, from_model: bool = False, fields: tuple[OutputField, ...] = (),
) -> IntentResult:
    if kind == "confirmation":
        question = "您是想先查看所带学生的姓名和班级吗？"
        pending = PendingClarification(
            kind="confirmation", topic="student_lookup", scope="my_students",
            missing_fields=("query_fields",), options=("roster",),
        )
    elif kind == "single_choice":
        question = ("您想在工作台查看所带学生的哪些信息？\n1. 姓名和班级\n2. 学号\n"
                    "请回复「第一个」「第二个」或「都要」。")
        pending = PendingClarification(
            kind="single_choice", topic="student_lookup", scope="my_students",
            missing_fields=("query_fields",), options=("roster", "student_id"),
        )
    else:
        view = _SCOPE_FIELDS.get(fields)
        if view:
            question = (f"您想查看哪些学生的{VIEW_LABELS[view]}？目前没有可沿用的名单。"
                        "如需查看全部所带学生，请回复「我所带的全部学生」。"
                        "只查一人时，请提供姓名和要查的字段。")
        else:
            question = ("请直接说明查询范围和字段，例如「我的学生名单」或「我所带学生的学号」。"
                        "查询单个学生时，请提供姓名和要查的字段。")
        pending = PendingClarification(
            kind="open", topic="student_lookup", missing_fields=("roster_scope",),
            confirmed_fields=fields if view else (),
        )
    return IntentResult(
        status="clarify_intent", path="model" if from_model else "session",
        clarification=Clarification(question=question, missing_fields=list(pending.missing_fields), pending=pending),
    )


def previous_field_prompt() -> IntentResult:
    pending = PendingClarification(kind="open", topic="student_lookup", scope="previous_group",
                                   missing_fields=("query_fields",))
    return IntentResult(status="clarify_intent", path="session", clarification=Clarification(
        question="上一批学生需要查看哪个字段？请回复「电话」或「邮箱」。",
        missing_fields=["query_fields"], pending=pending,
    ))


def previous_field_reply(pending: PendingClarification | None, text: str) -> tuple[OutputField, ...]:
    if (pending and pending.topic == "student_lookup" and pending.kind == "open"
            and pending.scope == "previous_group" and pending.missing_fields == ("query_fields",)):
        fields = contact_selection(text)
        if fields in {("phone",), ("email",)}:
            return fields
    return ()


def repeat_prompt(pending: PendingClarification, *, from_model: bool = False) -> IntentResult:
    if pending.topic == "student_lookup" and set(pending.missing_fields) & {"query_fields", "roster_scope"}:
        result = (previous_field_prompt() if pending.scope == "previous_group"
                  else roster_prompt(pending.kind, from_model=from_model, fields=pending.confirmed_fields))
        result.clarification.repeat = True
        return result
    if pending.options:
        labels = [REGISTRY[key].label for key in pending.options if key in REGISTRY]
        question = "请明确选择一项。您想" + "，还是".join(labels) + "？"
    else:
        question = "\n".join(QUESTIONS.get(key, "请补充要查询的事项。") for key in pending.missing_fields)
    return IntentResult(
        status="clarify_intent", path="model" if from_model else "session",
        clarification=Clarification(question=question, missing_fields=list(pending.missing_fields),
                                    pending=pending, repeat=True),
    )


def _model_selection(text: str, decision: ContextDecision, pending: PendingClarification) -> str | None:
    if (pending.kind != "single_choice" or decision.option not in pending.options or len(text) > 36
            or not re.fullmatch(r"[\u3400-\u9fff]+", text)
            or re.search(r"不|没|别|除|取消|发|导|其他|全校|另|电话|邮箱|联系|同时|以及|或者|还是", text)):
        return None
    # Strip only neutral wording around one choice. No new subjects, audiences or filters.
    answer = re.sub(r"^(?:我|想|只|需要|要|就|请|麻烦|帮我|给我|选|打算|看看?|了解|查询|用|那)+", "", text)
    answer = re.sub(r"(?:这一?|那一?)?(?:项|个|种)?(?:就行|好了|吧|即可)?$", "", answer)
    hints = [key for key, pattern in _CHOICE_HINTS.items() if re.fullmatch(pattern, answer)]
    if hints == [decision.option]:
        return decision.option
    return None


def resolve_reply(
    request: IntentRequest, decision: ContextDecision | None = None,
) -> IntentResult | list[Candidate] | None:
    """Return concrete server tasks or business candidates for the regular task builder."""
    snapshot = request.session_snapshot
    pending = pending_question(snapshot)
    if not pending:
        return None
    text = request.approved_message.strip(" 。，,？！?!")
    options = pending.options
    roster = pending.topic == "student_lookup" and pending.scope == "my_students"
    relation = "selection"
    selected = ()
    if decision:
        if decision.evidence.strip(" 。，,？！?!") != text:
            return repeat_prompt(pending, from_model=True)
        if decision.relation == "selection" and (key := _model_selection(text, decision, pending)):
            selected = (key,)
        elif decision.relation == "confirmation" and pending.kind == "confirmation" and re.fullmatch(
                r"(?:好[的啊]?|嗯|请|就)*(?:(?:按|照)(?:您|你)说的|这样|这么)(?:办|做|查|看|来)(?:吧|即可)?", text):
            selected, relation = options, "confirmation"
        elif decision.relation in {"negation", "cancellation"} and re.fullmatch(
                r"(?:这次|那就|先|暂时)?(?:不用了|不必了|不需要了|算了|取消|先放一放|不看了|不查了)", text):
            return cancel_reply()
        else:
            return repeat_prompt(pending, from_model=True)
    elif request.routing_version == "v2" and (fields := previous_field_reply(pending, text)):
        if request.roster_context != "listed":
            return roster_prompt("open", fields=fields)
        task = directory_task(_SCOPE_FIELDS[fields], previous=True)
        return IntentResult(status="matched", path="session", tasks=[task], context_relation="supplement")
    elif _NO.fullmatch(text):
        if pending.kind == "confirmation":
            result = roster_prompt("single_choice")
            result.context_relation = "negation"
            return result
        return repeat_prompt(pending)
    elif _YES.fullmatch(text):
        if pending.kind != "confirmation":
            return repeat_prompt(pending)
        selected, relation = options, "confirmation"
    elif match := _ORDINAL.fullmatch(text):
        if n := match["n"]:
            index = int(n) - 1 if n.isdigit() else "一二三四五六七八九".index(n)
        else:
            if match["side"] != "最后" and len(options) != 2:
                return repeat_prompt(pending)
            index = 0 if "前" in match["side"] else len(options) - 1
        if not 0 <= index < len(options):
            return repeat_prompt(pending)
        selected = (options[index],)
    elif _ALL.fullmatch(text):
        if pending.kind != "single_choice":
            return repeat_prompt(pending)
        selected = options
    elif roster and (match := _ROSTER_FIELD.fullmatch(text)):
        selected = ("student_id" if match["field"] in {"学号", "学生编号"} else "roster",)
        if selected[0] not in options or re.search(r"不|改|换|说错", text):
            relation = "correction"
    elif (pending.kind == "open" and pending.topic == "student_lookup" and not pending.scope
          and pending.missing_fields == ("roster_scope",) and own_scope_reply(text)):
        view = _SCOPE_FIELDS.get(pending.confirmed_fields)
        if not view or (request.routing_version != "v2" and view != "student_id"):
            return roster_prompt("single_choice")
        task = directory_task(view)
        task.source_turn_id = snapshot.source_turn_id
        return IntentResult(status="matched", path="session", tasks=[task], context_relation="supplement")
    else:
        return None

    if roster:
        # The ID view already includes each student's name and class. Never use the contact directory.
        view = "student_id" if "student_id" in selected else "roster"
        exclusions = ("phone", "email") if "不要联系方式" in text else ("phone",) if "不要电话" in text else ()
        task = directory_task(view, exclusions=exclusions)
        task.source_turn_id = snapshot.source_turn_id
        return IntentResult(status="matched", path="model" if decision else "session",
                            tasks=[task], context_relation=relation)

    choice = snapshot.pending_choice
    if not choice or not selected or any(key not in choice.options for key in selected):
        return repeat_prompt(pending)
    if len(selected) > 1 and not set(selected) <= {
        "academic_review", "career_advice", "student_lookup", "academic_risk", "warning_lookup",
    }:
        return repeat_prompt(pending)
    candidates = []
    for intent in selected:
        fields = dict(choice.option_fields.get(intent, {}))
        if choice.student_name and "student_name" in REGISTRY[intent].fields:
            fields.setdefault("student_name", choice.student_name)
        if intent == "rewrite_reply":
            return repeat_prompt(pending)
        candidates.append(Candidate(intent=intent, fields=fields))
    return candidates


def cancel_reply() -> IntentResult:
    return IntentResult(status="clarify_intent", path="session", context_relation="cancellation",
                        clarification=Clarification(question="已结束刚才的查询。接下来您想了解什么？",
                                                    missing_fields=["intent"]))
