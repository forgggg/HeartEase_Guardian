"""V2 semantic queries and the compatibility boundary with the V1 executor."""
import re

from ..campus_queries import (
    NAME,
    ProfileView,
    basic_student_fields,
    bounded_roster_text,
    personal_group_anchor,
    without_greeting,
)
from .diagnostics import Failure, Rejected
from .directory_evidence import MissingGroup, check_contact_fields, check_list
from .evidence import canonical_period, projection
from .models import (
    Candidate,
    IntentTask,
    OutputField,
    QueryProposal,
    QueryScope,
    QuerySpec,
)
from .registry import DIRECTORY_EXCLUSIONS, GROUP, METRICS, REGISTRY, ReadSpec
from .rules import (
    NEGATED_TASK,
    competing_subject,
    risk_focus,
    stated_name,
    student_reference,
)

_ID = re.compile(r"学号|学生编号")
_GROUP_NUMBER = re.compile(r"(他们|她们|学生|同学|这些人|这批人|那批人)(?:各自|对应)?的?编号")
_OWNER = re.compile(
    r"(?:我|本人|自己)(?:的|目前|现在|到底|究竟|都|正在|在|所|这边)*"
    r"(?:名下|手下|手底下|负责|带|管|指导|分管|辅导|跟进|班|接手|辖|这边的|这里的|的(?:学生|同学|班级))"
)
_PREVIOUS = re.compile(r"他们|她们|这些|上述|刚才|上面|上一轮|前面|这批|那批|名单里|名单中")
_RESTRICTED = re.compile(
    r"给(?:他|她|同事|老师|家长)|发给|发到|外发|发往|发出|跨|别院|外班|全系|全体|"
    r"所有人|同事|辅导员|老师|院系|年级|专业|筛选|只看男|只看女|男生|女生|"
    r"不(?:是|归|由|在|要|用|带|含|给|需要|属于|负责|显示)|排除|除了|剔除|学籍|生源|宿舍|班委|以及|另外|并且|再查"
)
_EXCLUSION = re.compile(r"(?:[，,、]?)(?:不要|不用|不含|不显示|不需要|别放|别列)(?:显示|列出|提供)?"
                        r"(?P<fields>(?:手机号?|电话号码?|电话|邮箱|联系方式|学号)"
                        r"(?:(?:和|、|及)(?:手机号?|电话号码?|电话|邮箱|联系方式|学号))*)$")


def _plain(text: str) -> str:
    return re.sub(r"\s+", "", without_greeting(text)).strip("。！？?!，,")


def _scope(task: IntentTask) -> QueryScope:
    if task.roster_scope == "previous":
        return "previous_group"
    if task.roster_scope == "own" or task.profile_view == "roster" or task.screen_focus:
        return "my_students"
    if task.intent == "todo_lookup":
        return "current_user"
    if task.intent == "rewrite_reply":
        return "current_session"
    if task.known_fields.get("student_name"):
        return "named_student"
    return "current_student" if task.subject_ref else "unspecified"


def describe_task(task: IntentTask, clause: str = "") -> QuerySpec | None:
    """Derive an up-to-date description after name resolution, resumption or correction."""
    spec = REGISTRY.get(task.intent)
    if not spec or not spec.reads:
        return None
    scope = _scope(task)
    outputs = None
    if task.intent == "academic_review":
        metric = ("graduation_gap" if task.known_fields.get("academic_focus") == "graduation_gap"
                  else METRICS.get(task.metric, "academic_record"))
        outputs = (metric,)
    elif task.intent == "student_lookup" and not task.profile_view:
        outputs = task.query.requested_fields if task.query else basic_student_fields(clause)
    for read in spec.reads:
        if scope in read.scopes and read.view == task.profile_view and (not outputs or outputs == read.outputs):
            return QuerySpec(operation=read.operation, scope=scope, requested_fields=read.outputs,
                             exclusions=task.query.exclusions if task.query else ())
    raise ValueError("旧任务没有对应的查询能力")


def directory_task(view: ProfileView, *, previous: bool = False,
                   exclusions: tuple[OutputField, ...] = ()) -> IntentTask:
    """Both the rule and candidate paths use the same read-only roster adapter."""
    spec = REGISTRY["student_lookup"]
    scope = "previous_group" if previous else "my_students"
    read = next(r for r in spec.reads if r.view == view and scope in r.scopes)
    return IntentTask(
        id="t1", intent="student_lookup", target=spec.target, profile_view=read.view,
        roster_scope=None if view == "roster" else ("previous" if previous else "own"),
        data_requirements=["authorized_roster"],
        query=QuerySpec(operation=read.operation, scope=scope, requested_fields=read.outputs, exclusions=exclusions),
    )


def is_directory_proposal(candidate: Candidate) -> bool:
    return bool(candidate.intent == "student_lookup" and candidate.query and (
        candidate.query.scope in GROUP or "student_id" in candidate.query.requested_fields
    ))


def unbound_group_number(text: str) -> bool:
    """A pronoun and a bare number label alone cannot establish group membership."""
    text = _plain(text)
    return bool(_GROUP_NUMBER.search(text) and _PREVIOUS.search(text) and not _OWNER.search(text)
                and bounded_roster_text(text) and not _RESTRICTED.search(text))


def verified_risk_category(candidate: Candidate, text: str) -> str | None:
    """Translate a closed category only after independently proving the focus.

    Literal slots are validated separately. A category never supplies a name,
    a period, a permission or a policy dependency.
    """
    label = candidate.fields.get("risk_type")
    if candidate.intent != "academic_risk" or label not in {
        "graduation", "graduation_delay", "延毕", "延期毕业", "毕业延期", "延迟毕业",
        "毕业风险", "延毕风险", "延期毕业风险", "毕业延期风险",
    } or (label in text and not label.isascii()):
        return None
    query = candidate.query
    if query:
        whole, quote = _plain(text), _plain(query.evidence)
        grounded = (query.operation == "assess" and query.requested_fields == ("risk",)
                    and query.scope in {"current_student", "named_student"}
                    and (whole == quote or covers_request(whole, quote)))
    else:
        # Legacy candidates have no quoted span. Require independent binding
        # to a single subject in this clause, with no inferred qualifications.
        anchor = stated_name(text)
        grounded = (bool(anchor and anchor == candidate.fields.get("student_name")
                         and not competing_subject(text, anchor))
                    or bool(candidate.use_subject and student_reference(text)))
        grounded = grounded and not re.search(r"[，,、]|以及|或者|只看|仅看|如果|另外|同时", _plain(text))
    if (not grounded or NEGATED_TASK.search(text)
            or re.search("不考虑|不涉及|不谈|无关|排除|毕业要求|毕业条件|培养方案|如何申请|办理|补办", text)):
        raise Rejected(Failure.FIELD, "缺少独立的毕业风险查询依据")
    focus = risk_focus(text)
    if focus is None and re.search("毕业|毕不了业", text) and re.search(
            "按期|按时|如期|准时|正常|顺利|推迟|拖|推后|延期|延迟|风险|悬|卡|毕不了业", text):
        focus = "graduation_delay"
    if focus != "graduation_delay":
        raise Rejected(Failure.FIELD, "风险类型与分句不符")
    return focus


def validate_proposal(candidate: Candidate, text: str, *, semantic_directory: bool = False) -> ReadSpec:
    """Check literal attribution separately from scope binding and live permissions."""
    query = candidate.query
    if not query or (query.evidence not in text and _plain(query.evidence) != _plain(text)):
        raise Rejected(Failure.SOURCE, "候选缺少本分句原文依据")
    try:
        read = REGISTRY[candidate.intent].resolve(query, from_model=True, semantic=semantic_directory)
    except ValueError as exc:
        raise Rejected(Failure.DOMAIN, "未开放的候选能力") from exc
    if query.filters:
        if any(not f.strip() or f not in text for f in query.filters):
            raise Rejected(Failure.SOURCE, "筛选条件没有本句依据")
        period = candidate.fields.get("time_range")
        if (not period or query.scope in GROUP
                or any(canonical_period(f) != canonical_period(period) for f in query.filters)):
            raise Rejected(Failure.DOMAIN, "执行器无法落实额外筛选")
    if query.scope in GROUP:
        if candidate.fields or candidate.use_subject or candidate.depends_on:
            raise Rejected(Failure.SUBJECT, "名册请求不能指定学生、附加筛选或依赖")
        return read
    if query.exclusions and read.view != "student_id":
        raise Rejected(Failure.FIELD, "该查询无法保证排除所选字段")
    name = candidate.fields.get("student_name")
    if query.scope == "named_student" and not (name and name in query.evidence):
        raise Rejected(Failure.SUBJECT, "姓名没有原文依据")
    if query.scope == "current_student" and not student_reference(query.evidence):
        raise Rejected(Failure.SUBJECT, "没有可绑定的明确指代")
    if (name and query.scope != "named_student") or (candidate.use_subject and query.scope != "current_student"):
        raise Rejected(Failure.SUBJECT, "范围和对象冲突")
    field = read.outputs[0]
    if candidate.intent == "academic_review":
        focus = projection(text)
        if focus.restricted or (field in METRICS.values() and (
            field not in projection(query.evidence).possible or focus.possible != {field}
        )) or (field == "academic_record" and focus.unresolved):
            raise Rejected(Failure.FIELD, "学业字段不符合原文或遗漏了条件")
    if candidate.intent == "student_lookup" and not read.view and (
        not re.search(r"专业|主修|班|基本情况|基本信息", query.evidence)
        or read.outputs != basic_student_fields(text) or read.outputs != basic_student_fields(query.evidence)
    ):
        raise Rejected(Failure.FIELD, "基础信息字段与原文不符")
    return read


def _constraints(text: str, query: QueryProposal) -> tuple[str, tuple[OutputField, ...]]:
    """Only remove exclusions the executor can enforce by its exact projection."""
    match = _EXCLUSION.search(text)
    actual: set[OutputField] = set()
    if match:
        fields = match["fields"]
        if "学号" in fields:
            actual.add("student_id")
        if re.search("电话|手机|联系方式", fields):
            actual.add("phone")
        if re.search("邮箱|联系方式", fields):
            actual.add("email")
        text = text[:match.start()]
    if not actual.issuperset(query.exclusions) or not actual.isdisjoint(query.requested_fields):
        raise Rejected(Failure.FIELD, "排除条件与原文不一致")
    return text, tuple(field for field in DIRECTORY_EXCLUSIONS if field in actual)


def single_id_subject(text: str, name: str) -> bool:
    # Inverted word order need not satisfy the fast path's leading-name grammar.
    # The candidate must still be one literal, delimited person, never a group.
    if re.search(r"所有|全部|这批|那批|学生们|同学们|名册|名单|以及|和|、|另|各自|分别|如果|只有|不含", text):
        return False
    anchor = stated_name(text)
    if anchor:
        return anchor == name
    before, _, after = text.partition(name)
    return bool(re.fullmatch(NAME, name) and text.count(name) == 1
                and (not before or re.search(r"(?:[，,]|查|看|帮|是|给|把|对|下|问|请|说|着|查查|看看|一下|核实|核对|提供|关于|的是|叫|调出|学生)$", before))
                and (not after or re.match(r"[，,的在那有用是这把我填登报校学同几记为给分档对怎叫名]|同学|学生|入学|来着|多少|本人|吗|呢", after)))


_COURTESY = re.compile(
    r"(?:谢谢(?:你|您)?|麻烦(?:你|您)?了|劳驾|请问|我想问(?:一?下)?|(?:我|让我)(?:确认|核对|核实|检查)(?:一?下)?)"
)


def covers_request(text: str, evidence: str) -> bool:
    """Ignore standalone courtesies only. All scope checks still use the full original text."""
    clauses = re.split("[，,]", text)
    while len(clauses) > 1 and _COURTESY.fullmatch(clauses[0]):
        clauses.pop(0)
    while len(clauses) > 1 and _COURTESY.fullmatch(clauses[-1]):
        clauses.pop()
    return clauses == re.split("[，,]", evidence)


def validate_directory(
    candidate: Candidate, clause: str, original: str, *, listed: bool, semantic: bool = True,
) -> tuple[ReadSpec, tuple[OutputField, ...]]:
    """A model can suggest a field projection but cannot provide a roster or subject reference."""
    read = validate_proposal(candidate, clause, semantic_directory=semantic)
    query = candidate.query
    text = _plain(original)
    evidence = _plain(query.evidence)
    allow_courtesy = query.scope == "named_student" or (semantic and query.scope in GROUP)
    complete = text == evidence or (allow_courtesy and covers_request(text, evidence))
    if text != _plain(clause) or not complete or candidate.depends_on:
        raise Rejected(Failure.SOURCE, "名册或学号查询须覆盖整句")
    text, exclusions = _constraints(text, query)
    if read.permission == "contact.read":
        text = check_contact_fields(text, read.outputs)
    if listed and query.scope == "previous_group" and not _ID.search(text):
        # A group's student numbers are meaningful here only. No class, document or other identifier.
        text = _GROUP_NUMBER.sub(r"\1学号", text)
    if "编号" in _ID.sub("", text):
        raise Rejected(Failure.FIELD, "未确认编号的类型")
    if bool(_ID.search(text)) != (read.view == "student_id"):
        raise Rejected(Failure.FIELD, "不得添加或遗漏学号")
    remaining = _ID.sub("", text)
    if semantic and query.scope in GROUP:
        # A leading transition belongs to this read. In any other position it
        # may introduce a second operation and must still fail the restriction.
        remaining = re.sub(r"^(?:请|麻烦)?再(?=查)", "", remaining)
    if query.scope not in GROUP and read.view == "student_id":
        # A numeric question about one identifier is not a count of people.
        remaining = re.sub(r"(?:学籍(?:里|中)的)?(?:学号|学生编号)(?:是)?(?:多少)?", "", text)
    if (not bounded_roster_text(remaining) or _RESTRICTED.search(remaining)
            or NEGATED_TASK.search(remaining)):
        raise Rejected(Failure.DOMAIN, "不能省略限定条件或额外操作")
    if query.scope in GROUP:
        previous = query.scope == "previous_group"
        if not previous and (not personal_group_anchor(remaining) or (not semantic and not _OWNER.search(remaining))):
            raise Rejected(Failure.SUBJECT, "本人带班范围不明确")
        if read.view == "roster_names" and not semantic:
            raise Rejected(Failure.FIELD, "未启用姓名投影")
        check_list(text, read.view, previous=previous, semantic=semantic)
        if previous and not listed:
            # Only a fully verified field request can become a resumable clarification.
            raise MissingGroup()
    elif read.view == "student_id":
        if _OWNER.search(remaining) or _PREVIOUS.search(remaining):
            raise Rejected(Failure.SUBJECT, "不能将群体查询转换成单人查询")
        name = candidate.fields.get("student_name")
        if query.scope == "named_student":
            if not name or competing_subject(evidence, name) or not single_id_subject(evidence, name):
                raise Rejected(Failure.SUBJECT, "单人学号需明确姓名")
        elif query.scope != "current_student" or stated_name(text):
            raise Rejected(Failure.SUBJECT, "缺少查询对象")
    return read, exclusions
