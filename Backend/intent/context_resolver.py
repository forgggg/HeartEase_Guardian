"""Bounded session operations and elliptical follow-ups. No history or database access."""
import re

from ..campus_queries import NAME
from .conversation import conversation_result
from .contracts import describe_task
from .evidence import canonical_period, projection
from .models import Clarification, HistoryQuery, IntentRequest, IntentResult, IntentTask
from .registry import REGISTRY
from .rules import QUESTIONS, name_reply, rule_candidate
from .session_queries import session_query
from .synthesis import synthesis_query

_END = " ？?！!。"
_PREFIX = r"(?:(?:长风|请问|请|麻烦|能不能|能否|可以|帮我|给我|我想知道|告诉我|还记得|你还记得|你记得)[，, ]*)*"
_WHEN = r"(?:之前|此前|以前|前面|最近|刚才|刚刚|刚|先前|上面|前边|在?(?:本次|这次|本|当前|这个)(?:对话|会话|聊天)(?:中|里)?)"
_ASK = r"(?:都|曾经|曾|一共|总共|又|还|分别)*(?:向[你您]|跟[你您])?(?:提问|问|提出|咨询)(?:了|过|到|的|[你您])*"
_HISTORY = re.compile(
    rf"{_PREFIX}(?:{_WHEN})?我(?:{_WHEN})?{_ASK}(?:的)?(?:些什么|什么|啥|哪些|哪几个|多少个?|几个|什么样的)(?:内容|事|问题|事情|提问)?"
    rf"|{_PREFIX}(?:回顾|列出|列一下|查看|看看|整理|回忆|查询|显示|回看|复述|重复)(?:一下)?(?!问题$)(?:我|我的)?(?:{_WHEN})?"
    rf"(?:我)?(?:{_ASK})?(?:的)?(?:所有|全部|历史)?(?:提问记录|提问历史|历史问题|提问|问题清单|问题|聊天记录|对话记录)"
    rf"|{_PREFIX}我(?:{_WHEN})?(?:的|{_ASK})(?:问题|提问)(?:都)?(?:有哪些|是什么|有哪几个|是哪些|有几个)"
)
_NUMBER = r"(?:[1-9]\d?|[一二两三四五六七八九十])"
_INDEX = re.compile(
    rf"{_PREFIX}(?:列出|回顾|看看)?(?:我)?(?:{_WHEN})?(?:{_ASK})?(?:的)?"
    rf"(?P<which>上一|上|最后一|最先|最初|最早|第{_NUMBER}|最近{_NUMBER}|前{_NUMBER})(?:个|条|次|轮)"
    rf"(?:我)?(?:{_ASK})?(?:的)?(?:提问|问题|消息|些什么|什么|啥)(?:问的是什么|是什么|是什么问题|是啥|问了什么|有哪些|吗)?"
)
_TOPIC = re.compile(
    rf"{_PREFIX}(?:{_WHEN})?我(?:{_WHEN})?(?:有没(?:有)?|有|是否|都)?{_ASK}(?:哪些|什么)?(?:关于|有关)?"
    r"(?P<topic>学业|成绩|学分|就业|求职|岗位|预警|毕业|延毕|学生信息|待办)(?:方面|相关)?的?(?:问题|内容|事情)?"
    r"(?:吗|么|没有|有哪些|了吗|没)?"
)
_NUMBER_MAP = dict(zip("一二三四五六七八九十", range(1, 11)), 两=2)


def history_query(text: str) -> HistoryQuery | None:
    value = text.strip(_END).removesuffix("吗").removesuffix("来着")
    if len(value) > 100:
        return None
    if re.fullmatch(rf"{_PREFIX}(?:我(?:刚才|刚刚|刚|上次)|(?:刚才|刚刚|上次)我){_ASK}(?:什么|啥|什么问题|问题是什么)", value):
        return HistoryQuery(position=-1)
    if re.fullmatch(rf"{_PREFIX}我(?:最早|最先|最初|一开始){_ASK}(?:什么|啥|什么问题)", value):
        return HistoryQuery(position=1)
    if match := _INDEX.fullmatch(value):
        which = match["which"]
        if which.startswith(("第", "最近", "前")):
            n = which.lstrip("第最近前")
            count = int(n) if n.isdecimal() else _NUMBER_MAP[n]
            if which.startswith("第"):
                return HistoryQuery(position=count)
            return HistoryQuery(first=count) if which.startswith("前") else HistoryQuery(recent=count)
        return HistoryQuery(position=-1 if which.startswith(("上", "最后")) else 1)
    if (match := _TOPIC.fullmatch(value)) and re.search("过|了|曾|有没有|之前|刚才", value):
        topic = match["topic"]
        return HistoryQuery(topic={"成绩": "学业", "学分": "学业", "求职": "就业", "岗位": "就业",
                                   "延毕": "毕业"}.get(topic, topic))
    if _HISTORY.fullmatch(value):
        return HistoryQuery()
    return None


_PERIOD = r"(?:这(?:个|一)?|本|上(?:个|一)?|下(?:个|一)?)学期"
_WHOM = rf"(?:他|她|该生|这位同学|这名同学|(?P<name>{NAME})(?:同学)?)"
_FOLLOW = re.compile(
    rf"(?P<prefix>那|那么|再看(?:看)?|换成|换作|改成|改为|更正为|我是说|我说的是|(?:我)?(?:刚才|刚刚)?(?:我)?说错了[，,]?是?)?[，, ]*"
    rf"(?:{_WHOM}的?)?(?P<period>{_PERIOD})?(?P<ending>呢|怎么样|如何|的呢)?"
)
_METRIC = re.compile(
    rf"(?:那|请问|请|帮我|给我|再|只|顺便|查询|查一下|查|看看|看下|看一下|还有|[，, ])*"
    rf"(?:{_WHOM}的?)?(?:{_PERIOD}的?)?"
    r"(?P<field>课程平均分|平均成绩|均分|平均分|绩点|已获学分|缺勤(?:次数|记录|情况)?)"
    r"(?:是多少|多少|几次|如何|怎么样|呢|吗)?"
)
_METRIC_READ = re.compile(rf"(?:那|再看(?:看)?|还有)?[，, ]*(?P<period>{_PERIOD})?的?(?P<metric>平均成绩|平均分|均分|绩点|已获学分|缺勤次数|学分|成绩)呢")
_CANCEL = re.compile(r"(?:刚才(?:那个|的)?|上一个|这(?:个|项)(?:任务|查询)?)?(?:先?不查了|不用查了|不问了|取消(?:查询|任务)?|算了(?:[，,]?不查了)?)")
_CONTACT = r"电话|手机(?:号)?|邮箱|联系方式"
_EXCLUDE_CONTACT = re.compile(
    rf"(?:(?:不要|不用|不查|不需要|别查)(?:再)?(?:看|查)?(?P<prefix>{_CONTACT})"
    rf"|(?P<suffix>{_CONTACT})(?:就)?(?:算了|不要了?|不用了?|不查了?))"
    r"(?:[，,]?(?:我)?(?:只想知道|只想看|只看|只要|改查|改成)?(?P<read>.+))?"
)


def academic_metric(text: str) -> str | None:
    # One execution can represent multiple questions after de-duplication. Only narrow
    # to one metric if the entire original request is a single-field read.
    match = _METRIC.fullmatch(text.strip(_END))
    if not match:
        return projection(text).metric
    metric = match["field"]
    if metric.startswith("缺勤"):
        return "缺勤次数"
    return metric if metric in {"绩点", "已获学分"} else "平均分"


def _clarify(question: str) -> IntentResult:
    return IntentResult(status="clarify_intent", path="session",
                        clarification=Clarification(question=question, missing_fields=["intent"]))


def resolve_context(request: IntentRequest) -> IntentResult | None:
    snapshot = request.session_snapshot
    text = request.approved_message.strip(_END)
    if synthesis := synthesis_query(text):
        task = IntentTask(id="t1", intent="context_synthesis", target="changfeng", synthesis=synthesis)
        return IntentResult(status="matched", path="rules", tasks=[task], context_relation="history_reference")
    query = history_query(text)
    if ("轮" in text or not query) and (operation := session_query(text)):
        intent = "session_summary" if operation.operation in {"summary", "pending"} else "history_lookup"
        task = IntentTask(id="t1", intent=intent, target="changfeng", session_query=operation)
        return IntentResult(status="matched", path="rules", tasks=[task], context_relation="history_reference")
    if query:
        task = IntentTask(id="t1", intent="history_lookup", target="changfeng", history_query=query)
        return IntentResult(status="matched", path="rules", tasks=[task], context_relation="history_reference")
    if (snapshot.pending_tasks or snapshot.pending_choice or snapshot.pending_clarification
            or snapshot.subject_ref) and _CANCEL.fullmatch(text):
        result = _clarify("已结束刚才的查询。接下来您想了解什么？")
        result.context_relation = "cancellation"
        return result

    previous = snapshot.last_student_task
    # A correction must refer to the actual, still verified previous task.
    has_previous = (snapshot.subject_ref and previous and previous.subject_ref == snapshot.subject_ref
                    and not (snapshot.pending_tasks or snapshot.pending_choice or snapshot.pending_clarification
                             or previous.missing_fields or previous.depends_on or previous.profile_view
                             or previous.roster_scope or previous.screen_focus))
    if has_previous and request.routing_version == "v2":
        switch = re.fullmatch(r"(学业|学习|成绩|求职|就业)(?:情况|方面|方向|建议)?呢", text)
        if switch and previous.intent in {"career_advice", "academic_review"}:
            intent = "career_advice" if switch[1] in {"就业", "求职"} else "academic_review"
            spec = REGISTRY[intent]
            task = IntentTask(id="t1", intent=intent, target=spec.target, subject_ref=snapshot.subject_ref,
                              source_turn_id=snapshot.source_turn_id, data_requirements=list(spec.data))
            return IntentResult(status="matched", path="session", tasks=[task],
                                context_relation="topic_switch" if intent != previous.intent else "continuation")
        amend = re.fullmatch(rf"不是({_PERIOD}|{NAME})[，,]?(?:应当|应该)?是({_PERIOD}|{NAME})", text)
        if amend and previous.intent in {"academic_review", "career_advice", "warning_lookup", "academic_risk"}:
            old, new = amend.groups()
            if (re.fullmatch(_PERIOD, old) and re.fullmatch(_PERIOD, new)
                    and previous.known_fields.get("time_range") == canonical_period(old)):
                text = "更正为" + new
            elif (name_reply(old) and name_reply(new) and previous.known_fields.get("student_name", old) == old):
                text = "改成" + new
            else:
                return _clarify("请确认要更正的学生和查询条件。")
    if snapshot.subject_ref and (change := _EXCLUDE_CONTACT.fullmatch(text)):
        read = change["read"]
        if not read:
            result = _clarify("本轮不查询联系方式。您还想查看哪些信息？")
            result.context_relation = "negation"
            return result
        if (not snapshot.pending_tasks and not snapshot.pending_choice
                and (focus := _METRIC.fullmatch(read)) and not focus["name"]
                and re.search(r"他|她|该生|这位同学|这名同学", read)):
            fields = {}
            if term := re.search(_PERIOD, read):
                fields["time_range"] = {"上": "上学期", "下": "下学期"}.get(term[0][0], "本学期")
            task = IntentTask(
                id="t1", intent="academic_review", target="xuehai", subject_ref=snapshot.subject_ref,
                source_turn_id=snapshot.source_turn_id, known_fields=fields, metric=academic_metric(read),
                data_requirements=list(REGISTRY["academic_review"].data), changed_fields=list(fields),
            )
            contact = change["prefix"] or change["suffix"]
            excluded = ("phone", "email") if contact == "联系方式" else ("email",) if contact == "邮箱" else ("phone",)
            task.query = describe_task(task).model_copy(update={"exclusions": excluded})
            return IntentResult(status="matched", path="session", tasks=[task], context_relation="correction")
    metric = _METRIC_READ.fullmatch(text)
    match = _FOLLOW.fullmatch(text)
    if not metric and not (match and (match["period"] or (match["name"] and (
            match["ending"] == "呢" or match["prefix"] in {"换成", "换作", "改成", "改为"})))):
        return None
    name = match["name"] if match else None
    if name and (not name_reply(name) or rule_candidate(name, in_sequence=False)):
        return None
    period = (metric or match)["period"]
    if period:
        period = {"上": "上学期", "下": "下学期"}.get(period[0], "本学期")
    if period and not name and not metric and not snapshot.pending_choice and len(snapshot.pending_tasks) == 1:
        pending = snapshot.pending_tasks[0]
        if (pending.intent == "academic_review" and pending.missing_fields == ["student_name"]
                and not pending.depends_on and not pending.known_fields.get("academic_focus")):
            task = pending.model_copy(update={
                "known_fields": {**pending.known_fields, "time_range": period},
                "source_turn_id": snapshot.source_turn_id, "changed_fields": ["time_range"],
            })
            return IntentResult(
                status="matched", path="session", tasks=[task], context_relation="supplement",
                clarification=Clarification(question=QUESTIONS["student_name"], task_ids=[task.id],
                                            missing_fields=["student_name"]),
            )
    if snapshot.pending_tasks or snapshot.pending_choice:
        return None if metric else _clarify("请说明要继续的查询事项和对象。")
    if (not has_previous or previous.intent not in {"academic_review", "career_advice",
                                                                "academic_risk", "warning_lookup"}):
        if metric:
            return None
        if name:
            return conversation_result("unclear", text, path="rules", name=name)
        return _clarify("请说明想查询哪位同学的哪项学期信息，例如成绩、绩点或预警记录。")
    if metric and previous.intent != "academic_review":
        return None
    fields = dict(previous.known_fields)
    if period:
        if previous.intent == "career_advice" or fields.get("academic_focus") == "graduation_gap":
            return _clarify("您想查这个学期的成绩、学分还是预警记录？请说明查询事项。")
        fields["time_range"] = period
    if name:
        fields["student_name"] = name
    if metric:
        fields.pop("academic_focus", None)
    task = previous.model_copy(update={
        "id": "t1", "known_fields": fields, "subject_ref": None if name else snapshot.subject_ref,
        "resume_task_id": None, "source_turn_id": snapshot.source_turn_id,
        "changed_fields": [key for key in fields if fields[key] != previous.known_fields.get(key)],
        "metric": academic_metric(text) if metric else previous.metric,
    })
    correction = match and match["prefix"] and re.search("错|改|更正|是说|说的是", match["prefix"])
    return IntentResult(status="matched", path="session", tasks=[task],
                        context_relation="correction" if correction else "subject_switch" if name else "continuation")
