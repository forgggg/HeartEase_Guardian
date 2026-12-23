"""Narrow, full-sentence requests for a new result based on this conversation."""
import re

from ..campus_queries import NAME
from .models import SynthesisQuery
from .rules import name_reply

_HISTORY = r"(?:刚才|刚刚|前面|之前|此前|上面|本次|这次|这段|当前)"
_CONTEXT = rf"(?:我们)?{_HISTORY}(?:我们)?(?:的)?(?:讨论|会话|对话|交流|聊天|分析|沟通|查询|聊|提到|发现|说)?(?:过|了)?(?:中|里)?(?:的)?"
_DOMAIN = {
    "academic_risk": r"学业风险|毕业风险|延毕风险|风险研判|风险",
    "academic_review": r"学业(?:情况|表现)?|学习(?:情况)?|成绩(?:情况)?",
    "career_advice": r"就业(?:情况|方向|建议|准备)?|求职(?:情况|意向|方向)?|岗位推荐",
    "warning_lookup": r"预警(?:情况|记录)?",
}
_FIELD = "(?:" + "|".join(_DOMAIN.values()) + ")"
_FIELDS = rf"{_FIELD}(?:(?:和|及|与|、|以及){_FIELD}){{0,3}}"
_PREFIX = r"(?:长风[，, ]*)?(?:麻烦|能否|可以|请问|请)?(?:再)?(?:帮我|给我|为我)?"
_WHO = rf"(?:(?P<name>{NAME})(?:同学)?|她|他|这位同学|该生|这个学生|这名学生)"
_RETURN = rf"(?:(?:回到|继续讨论)(?:刚才|之前)?(?P<back>{NAME})(?:同学)?(?:的)?(?:话题|问题|情况)[，,]?)?"
_PERSON = re.compile(
    rf"{_RETURN}(?:(?:结合|根据|综合|基于|参考)(?:一下)?)?(?P<context>{_CONTEXT})?"
    rf"(?:(?:为|给|针对)?{_WHO}的?)?(?P<fields>{_FIELDS})?(?:的)?"
    r"(?:情况|结果|分析结果|信息|内容|资料|讨论|问题|表现)?[，, ]*"
    r"(?:请|再)?(?:帮我|给我|为我)?(?:(?:为|给)(?:他|她|该生|这位同学))?"
    r"(?:制定|制订|拟定|拟|生成|准备|安排|整理|设计|写|做|列出|给出|提供|规划|出|提|给|分析)?"
    r"(?:一下)?(?:一份|一套|一次|一场|一个|一些|几点|些|个|份)?(?:有针对性的|具体的|后续的|后续)?"
    r"(?P<goal>(?:个性化|学生|学业|综合)?帮扶(?:方案|计划|建议)|辅导(?:方案|计划|建议)|"
    r"(?:谈心谈话|谈心|谈话|面谈|沟通)(?:的)?(?:提纲|大纲|提要|问题|建议|要点|方案|计划)?|"
    r"建议|工作重点|跟进建议|跟进计划|综合分析|分析一下)(?:吧|可以吗|好吗)?"
)
_COMPARE = re.compile(
    rf"(?:比较|对比|分别分析|分别看看)(?:一下)?(?:{_CONTEXT})?"
    rf"(?:(?:这|那)?(?:两|2)(?:位|名|个)(?:同学|学生)|(?P<a>{NAME})(?:同学)?(?:和|与|、)(?P<b>{NAME})(?:同学)?)"
    r"(?:的)?(?:情况|关注点|问题|重点)?[，,]?(?:各自|分别)?(?:的)?(?:需要|应该|要|需|应)?"
    r"(?:优先|重点)?(?:关注|跟进|注意)?(?:的)?(?:问题|事项|重点|情况|关注点|什么|哪些问题|有哪些)?"
)
_CHECKLIST = re.compile(
    rf"(?:整理|梳理|总结|列出|汇总|区分|盘点)(?:一下|下)?{_CONTEXT}"
    r"(?:已经|已)?(?:确定|确认|核实|查明|明确)(?:的)?(?:情况|事实|事项|问题|内容|结论)?[，,]?(?:和|及|与|以及|还有|、)"
    r"(?:仍然|仍|还|尚)?(?:需要|需|要|待|未)(?:进一步)?(?:核实|确认|确定|明确|补充)(?:的)?(?:情况|事实|事项|内容|问题|信息|结论)?"
)


def synthesis_query(text: str) -> SynthesisQuery | None:
    value = text.strip(" \n\t。？?！!，,")
    if not value or len(value) > 128:
        return None
    value = re.sub("^" + _PREFIX, "", value, count=1)
    if _CHECKLIST.fullmatch(value):
        return SynthesisQuery(purpose="checklist")
    if pair := _COMPARE.fullmatch(value):
        names = (pair["a"], pair["b"]) if pair["a"] else ()
        if len(set(names)) != len(names) or not all(name_reply(n) for n in names):
            return None
        return SynthesisQuery(purpose="comparison", names=names)
    match = _PERSON.fullmatch(value)
    if not match or (match["name"] and match["back"] and match["name"] != match["back"]):
        return None
    name = match["name"] or match["back"]
    if name and (not name_reply(name) or re.fullmatch(_FIELD, name)):
        return None
    # Keep standalone writing requests and ordinary career/academic questions on their original paths.
    goal = match["goal"]
    if not (match["context"] or match["back"] or name or re.search(r"她|他|该生|这位同学|这名学生|这个学生", value)):
        return None
    if "帮扶" in goal or "辅导" in goal:
        purpose = "support"
    elif re.match("谈心|谈话|面谈|沟通", goal):
        purpose = "conversation"
    elif match["context"] or match["back"]:
        purpose = "advice"
    else:
        return None
    parts = re.split(r"和|以及|与|及|、", match["fields"] or "")
    domains = tuple(key for key, pattern in _DOMAIN.items() if any(re.fullmatch(pattern, part) for part in parts))
    risk = "graduation_delay" if {"毕业风险", "延毕风险"}.intersection(parts) else None
    return SynthesisQuery(purpose=purpose, names=(name,) if name else (), domains=domains, risk_type=risk)
