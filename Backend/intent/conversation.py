"""Standalone conversation routing. No access to session records or student services."""

import re
from functools import lru_cache
from typing import Literal

from ..campus_queries import NAME, without_greeting
from ..moderation.local_review import DEFAULT_RULES, Ruleset
from ..moderation.redaction import question_content
from .models import Clarification, ConversationIntent, IntentChoice, IntentResult, IntentTask
from .rules import PATTERNS, stated_name

CapabilityGap = Literal["booking_unsupported", "delivery_unsupported", "live_unavailable", "schedule_unsupported"]

_END = " \t\n，,。.!！?？～~"
_THANKS = re.compile(r"(?:好[的哒]?[,，]?)?(?:非常|十分)?(?:多谢|谢谢|感谢|辛苦了|再见|拜拜|在吗|在不在|thanks?|bye)(?:你|啦|了|呀|啊|长风)*", re.I)
_HELP = re.compile(
    r"(?:请问)?(?:长风[,，]?)?(?:你是谁|介绍一下你自己|怎么使用你|你(?:能|可以)(?:帮我)?(?:做|干|查|查询)什么|"
    r"(?:你|长风|工作台)(?:都)?(?:有|支持)(?:什么|哪些)功能|(?:你的?)?(?:服务范围|功能)(?:是什么|有哪些)?|怎么用长风)"
)
_MEMORY_HELP = re.compile(
    r"(?:请问)?(?:长风[,，]?)?你(?:有(?:没有)?记忆(?:功能|能力)?|能(?:不能)?(?:记住|记得|回顾)"
    r"(?:我|我们)?(?:之前|刚才|以前|前面)?(?:说过的话|问过的问题|的提问|的对话|的聊天记录))(?:吗|么|呢)?"
)
_VAGUE = re.compile(
    rf"(?:请)?(?:帮我)?(?:看看|看下|看一下|查查|了解一下)?"
    rf"(?:(?:这|那)(?:个|位)(?:学生|同学)|他|她|该生|(?P<name>{NAME})(?:同学)?)(?:最近|近来|现在)?(?:怎么样|咋样|如何|呢)"
)
# A request to draft a notice is distinct from a lookup of an existing notice.
_DRAFT = re.compile(
    r"(?:请|麻烦|能否|能不能|可以)?(?:帮我|给我|为我|替我)?(?:起草|拟写?|撰写|写|草拟|生成)"
    r".{0,90}(?:通知|文案|发言稿|演讲稿|倡议书|邀请函|班会稿|邮件|短信|小说|故事|诗)(?:吗|么|吧)?"
)
_KNOWLEDGE = re.compile(r"(?:请问|请|能否|帮我)?(?:什么是|解释一下|介绍一下|科普一下).{1,45}")
# Free generation never resolves a subject or reads authoritative school information.
_PROTECTED = re.compile(
    rf"(?:给|替|针对|关于|为){NAME}(?:同学|写|的|生成|整理|拟)|{NAME}同学|"
    r"学号|身份证|电话|手机|邮箱|联系方式|通讯录|名单|学籍|档案|画像|个人信息|基本信息|个人资料|"
    r"我(?:的|带|负责)学生|(?:他|她)的|该生|[这那](?:位|个)同学|上(?:次|条|一条|面)|刚才|之前的|前面|"
    r"待办|成绩|绩点|学分|挂科|考勤|缺勤|修读|学业情况|预警记录|延毕|毕业要求|培养方案|本校|我校|"
    r"校内(?:文件|通知|制度|规定|安排)|查询|调取|导出|已隐藏|已脱敏|[0-9]{8,}|@|"
    r"原始记录|系统记录|预警名单|风险研判|招聘记录|就业情况|班级信息|发送给|群发|代发|发给全班"
)


TOPIC_QUESTION = "您想查学校发布的相关通知，还是了解某项具体安排？"


@lru_cache(maxsize=1)
def _topic_terms() -> frozenset[str]:
    # Share the vocabulary only. Topic recognition takes place after safety approval.
    rules = Ruleset.model_validate_json(DEFAULT_RULES.read_text(encoding="utf-8"))
    return frozenset(term for rule in rules.keywords
                     if rule.category == "political_context" and "input" in rule.directions
                     for term in rule.terms)


def is_standalone_topic(text: str) -> bool:
    value = without_greeting(question_content(text)).strip(_END + "《》「」“”")
    return value in _topic_terms()


def capability_gap(text: str) -> CapabilityGap | None:
    value = text.strip(_END)
    if re.match(r"^(?:请|麻烦)?(?:帮我|给我|为我)?(?:预?订|买|购买|抢).{0,28}(?:机票|火车票|车票|酒店)", value):
        return "booking_unsupported"
    if re.search(PATTERNS["rewrite_reply"], value):
        return None
    if re.match(
        r"^(?:请|麻烦|能否|能不能|可以)?(?:帮我|给我|替我|为我)?(?:安排|预订|预约|创建|新建|新增|添加|设置|取消|删除|修改)"
        r"(?!.*(?:文案|通知|流程|方案|提纲|模板|草稿|怎么|如何|有哪些)).{0,35}(?:会议室|会议|班会|日程|待办|提醒|日历)", value,
    ):
        return "schedule_unsupported"
    if re.match(
        r"^(?:请|麻烦|能否|能不能|可以)?(?:帮我|给我|替我)?(?:给(?:(?!写|草拟|起草).){1,15}?)?(?:把.{1,40}?)?"
        r"(?:转发|群发|发送|发布|发给|发到|发(?:个|一份|一条)?.{0,15}(?:通知|短信|邮件|消息)|通知全班)", value,
    ):
        return "delivery_unsupported"
    if re.fullmatch(
        r"(?!(?:解释|什么是|为什么|如何|怎么|写|介绍|科普))(?:请)?(?:帮我|给我)?"
        r"(?:查一下|查查|查询?|看看|告诉我)?[\u4e00-\u9fff]{0,10}"
        r"(?:天气(?:预报)?|气温|实时股价|热搜(?:榜)?|实时路况)(?:如何|怎么样|是什么|有哪些|是多少|多少度|好不好)?", value,
    ):
        return "live_unavailable"
    return None


def safe_for_generation(text: str) -> bool:
    return not (_PROTECTED.search(text) or stated_name(text) or capability_gap(text))


def conversation_result(
    intent: ConversationIntent, text: str, *, path: Literal["rules", "model"], name: str | None = None,
) -> IntentResult:
    clarification = None
    if intent == "unclear":
        name = name or stated_name(text)
        if name or re.search("学生|同学|该生|他|她", text):
            clarification = Clarification(
                question="您想了解这位学生的基本信息、学业情况，还是就业方向？",
                missing_fields=["intent"],
                choice=IntentChoice(options=["student_lookup", "academic_review", "career_advice"],
                                    student_name=name),
            )
        else:
            clarification = Clarification(
                question="您想解决什么问题？可以说说要查的事项、想了解的知识，或需要起草的内容。",
                missing_fields=["intent"],
            )
    return IntentResult(status="matched", path=path, clarification=clarification,
                        tasks=[IntentTask(id="t1", intent=intent, target="changfeng")])


def direct_conversation(text: str) -> IntentResult | None:
    value = text.strip(_END)
    if not without_greeting(text) or _THANKS.fullmatch(value):
        return conversation_result("small_talk", text, path="rules")
    if _HELP.fullmatch(value) or _MEMORY_HELP.fullmatch(value):
        return conversation_result("product_help", text, path="rules")
    if capability_gap(text):
        return IntentResult(status="out_of_scope", path="rules")
    if match := _VAGUE.fullmatch(value):
        return conversation_result("unclear", text, path="rules", name=match["name"])
    if re.fullmatch(r"(?:请)?(?:帮我|随便)?(?:看看|查查|看一下|看下)(?:(?:这|那)(?:个|位)(?:学生|同学))?", value):
        return conversation_result("unclear", text, path="rules")
    if re.fullmatch(r"(?:我|这|那)?(?:也)?(?:不知道|不清楚)?(?:该|要)?怎么办(?:呢|啊)?", value):
        return conversation_result("unclear", text, path="rules")
    if safe_for_generation(text):
        if _DRAFT.fullmatch(value):
            return conversation_result("writing_assist", text, path="rules")
        if _KNOWLEDGE.fullmatch(value) and not re.search("制度|规定|政策|通知|风险|预警|就业|岗位|学业|专业|班级", value):
            return conversation_result("general_qa", text, path="rules")
    return None
