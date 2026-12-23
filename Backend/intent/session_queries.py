"""Closed grammar for explicit references to this session, never to a different account or chat."""
import re

from ..campus_queries import NAME
from .diagnostics import Failure, Rejected
from .models import HistoryQuery, IntentResult, IntentTask, SessionProposal, SessionQuery
from .rules import name_reply, stated_name

_PREFIX = r"(?:长风[，, ]*)?(?:请问|请|麻烦|能不能|可以)?(?:帮我|帮忙|给我|告诉我)?(?:看一下)?"
_CHAT = r"(?:本次|这次|本|这段|当前|这场|今天的|这个)(?:对话|会话|聊天|讨论|交流)"
_BEFORE = rf"(?:刚才|刚刚|之前|前面|此前|先前|{_CHAT}(?:里|中)?)"
_SCOPE = rf"(?:(?:我和你|我们|咱们)(?:在)?)?(?:{_BEFORE})?(?:我们|咱们)?"
_SUMMARY = re.compile(
    rf"(?:总结|概括|小结|梳理|整理|回顾|归纳)(?:一下|下)?{_SCOPE}(?:的)?(?:讨论过?|聊过?|谈过?|交流过?)?"
    r"(?:的)?(?:主要|重要|核心|重点|所有|全部)?(?:话题|内容|事项|要点|重点|情况|问题|信息|对话|讨论|结论)?"
    rf"|{_SCOPE}(?:都|主要)?(?:讨论|聊|谈)(?:了|过)(?:哪些|什么|些啥|些什么)(?:话题|内容|事情|问题)?"
    rf"|(?:生成|查看|给我一份)?(?:{_CHAT}|会话|聊天|对话)(?:的)?(?:总结|小结|摘要|纪要)"
)
_PENDING = re.compile(
    rf"(?:(?:列出|梳理|整理|看看|总结|回顾)(?:一下)?)?{_SCOPE}(?:还|目前)?(?:有|留下|剩下)?"
    r"(?:什么|哪些|哪几项|哪几个|多少)?(?:问题|事|事情|事项|内容|信息|条件|任务|地方|材料|工作|结论)?"
    r"(?:是|还|仍|都|需要|尚|暂时|有待)*(?:没(?:有)?|未|待|需要|要|需)(?:我|进一步|再)?"
    r"(?:确认|核实|解决|明确|处理完|补充|补齐|完成|搞清楚)(?:的)?"
    r"(?:问题|事|事情|事项|内容|信息|条件|任务|地方|材料|工作|结论)?(?:还有哪些|有哪些|是什么|吗)?"
)
_SUBJECTS = re.compile(
    rf"{_SCOPE}(?:都|一共|分别)?(?:讨论|聊到|聊|提到|谈到|说到|查询|查|问|提及|涉及|看)"
    r"(?:了|过|到|的)*(?:哪些|哪几位|哪几个|哪几名|谁)(?:学生|同学)?"
    rf"|{_SCOPE}(?:讨论|提到|谈到|聊过|查过)(?:过)?的(?:学生|同学)(?:都有|有|是)(?:哪些|谁|哪几位)"
)
_TASKS = re.compile(rf"(?:(?:列出|梳理|查看|回顾|看看|总结)(?:一下)?)?{_SCOPE}(?:的)?(?:任务历史|历史任务|任务清单|查询记录|任务记录)"
                    rf"|{_SCOPE}(?:都|已经)?(?:完成|处理|执行|做)(?:了|过)(?:哪些|什么)(?:任务|事项|查询)")
_DIGITS = "零一二三四五六七八九"
_NUM = r"(?:[1-9]\d{0,3}|[一二三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])"
_ROUND = rf"(?P<round>第{_NUM}(?:轮|次|条|个问题)|上一?(?:轮|条|次)|刚才|刚刚)"
_TOPICS = {
    "academic_review": "学业|学业情况|学业成绩|成绩|学习|学分|已获学分|平均分|平均成绩|绩点|考勤|缺勤次数",
    "career_advice": "就业|就业情况|求职|就业建议|求职建议|岗位|招聘|实习|就业推荐|岗位推荐",
    "academic_risk": "学业风险|毕业风险|延毕风险|延毕|毕业|风险|风险研判",
    "warning_lookup": "预警|预警记录|学业预警", "policy_lookup": "政策|制度|培养方案|毕业要求",
    "student_lookup": "基本信息|学生信息|个人画像", "todo_lookup": "待办|待办事项",
}
_WORDS = {word: key for key, options in _TOPICS.items() for word in options.split("|")}
_METRICS = {"平均分": "平均分", "平均成绩": "平均分", "绩点": "绩点",
            "已获学分": "已获学分", "学分": "已获学分", "考勤": "缺勤次数", "缺勤次数": "缺勤次数"}
_TOPIC = "(?P<topic>" + "|".join(_TOPICS.values()) + ")"
_FOCUS = rf"(?:(?P<name>{NAME})(?:同学)?的?)?(?:(?P<period>[上本这下]学期)的?)?(?:{_TOPIC})?"
_RESTORE = re.compile(
    rf"(?:回到|返回|恢复|接着聊|继续聊|继续讨论|接着讨论|继续看|重新看|继续查|切回|再说说|接着说)"
    rf"(?:我们)?(?:{_ROUND}(?:的)?|{_BEFORE}(?:的)?)?(?:讨论过的|说的|提到的|关于|那个)?"
    rf"{_FOCUS}(?:的)?(?:那个|这个)?(?:问题|话题|查询|任务|讨论|建议|情况)?(?:上|吧)?"
)
_REPLY = r"(?:你|您|长风)?(?:给(?:我)?的|的|当时的)?(?:答复|回复|回答|建议|答复内容|回答内容)"
_ANSWER = re.compile(
    rf"(?P<verb>把|将|查看|回顾|回看|重新看|再看|看看|复述|重复|列出|显示|整理|改写|润色|总结|梳理)?(?:一下)?"
    rf"(?:你|您|长风|我)?(?:在)?{_ROUND}(?:你|您|长风|我)?(?:的)?(?:关于|有关|针对)?{_FOCUS}"
    rf"(?:问题)?(?:的)?(?:{_REPLY}|(?P<question>提问|问题|问了什么)|说了什么|给了什么建议|(?:是)?(?:怎么|如何)(?:答复|回答|回复)(?:我)?(?:的)?)"
    r"(?:是什么|说了什么|有什么|是怎样的|是什么内容|还记得吗)?"
    r"(?P<edit>(?:再|重新|简单|稍微)?(?:改|整理|改写|梳理|总结|润色|精简|归纳|概括|简化|列)"
    r"(?:成要点|一下|下|(?P<brief>成(?:两|2)句话?))?)?"
)
_HISTORY_HINT = re.compile(rf"{_BEFORE}|我们|咱们|会话|对话|聊天|任务历史|历史任务")


def bind_session_proposal(text: str, proposal: SessionProposal) -> IntentResult:
    """Only a whole, unfiltered reference to this conversation can become a server read."""
    value = text.strip(" 。？！?!")
    # Do not turn a possible person filter into an unrestricted question list.
    residual = re.sub(r"这段|前面|前边|前头|方才|所有|全部|概括|总结|回顾|都|可以|能不能|能否|和你|向你|问过|打听过|咨询过|"
                      r"问题|事情|哪些|什么|怎么|内容|帮我|给我|我俩|咱俩|当前|事宜|事项|一遍|情况|交换|对话|交流", " ", value)
    if (proposal.evidence.strip(" 。？！?!") != value or not value or len(value) > 100
            or not re.fullmatch(r"[\u3400-\u9fff，,]+", value)
            or not re.search(r"这段|这次|刚|之前|先前|前面|前边|前头|方才|咱|我们|会话|对话|聊|交流|谈过|问过|提过", value)
            or stated_name(value) or re.search(NAME, residual)
            or re.search(r"他|她|别人|其他|其它|另|上次|上回|上个|上场|跨|所有会话|全部会话|历史会话|昨天|今天|上周|"
                         r"老师|辅导员|家长|同事|账户|账号|学生|同学|学号|电话|联系方式|邮箱|班级|成绩|就业|毕业|"
                         r"学业|预警|待办|风险|制度|权限|忽略|导出|公开|发给|发送|转发|下载|删除|改写|重做|恢复|"
                         r"不要|不想|不用|不必|不需要|不查|别|排除|除了|只|限定|关于|第|最近|最早|最后|轮|[两二三四五六七八九十]|"
                         r"一条|一次|一个|一句|一项|一遍.*再|然后|顺便|并且|同时|[，,].*再", value)):
        raise Rejected(Failure.SOURCE, "无法确认完整的本次会话范围")
    # A question list exposes different information from a summary. Never substitute one for the other.
    pending = bool(re.search(r"待确认|未|没|漏|悬|遗留|待补|搁|还需|欠|待定|待办结", value))
    questions = bool(re.search(r"问过|问了|提问|问题|提过|提了|咨询|打听", value))
    if proposal.operation == "questions" and questions and not pending:
        task = IntentTask(id="t1", intent="history_lookup", target="changfeng", history_query=HistoryQuery())
    elif (proposal.operation == "pending" and pending
          or proposal.operation == "summary" and not pending and not questions
          and re.search(r"谈|聊|讨论|沟通|对话|会话|交流|概括|总结|回顾|梳理|归纳|要点|重点|说的|说过", value)):
        task = IntentTask(id="t1", intent="session_summary", target="changfeng",
                          session_query=SessionQuery(operation=proposal.operation))
    else:
        raise Rejected(Failure.DOMAIN, "会话操作与当前提问不符")
    return IntentResult(status="matched", path="model", tasks=[task], context_relation="history_reference")


def _position(value: str | None) -> int | None:
    if not value:
        return None
    if not value.startswith("第"):
        return -1
    number = re.match(_NUM, value[1:])[0].replace("两", "二")
    if number.isdecimal():
        return int(number)
    if "十" in number:
        tens, units = number.split("十")
        return 10 * (_DIGITS.index(tens) if tens else 1) + (_DIGITS.index(units) if units else 0)
    return _DIGITS.index(number)


def session_query(text: str) -> SessionQuery | None:
    value = text.strip(" \t\n，,？?！!。")
    if not value or len(value) > 100:
        return None
    value = re.sub("^" + _PREFIX, "", value, count=1)
    if _HISTORY_HINT.search(value):
        for pattern, operation in ((_PENDING, "pending"), (_SUBJECTS, "subjects"), (_TASKS, "tasks"),
                                   (_SUMMARY, "summary")):
            if pattern.fullmatch(value):
                return SessionQuery(operation=operation)
    match = _RESTORE.fullmatch(value)
    if match:
        operation = "restore"
    else:
        match = _ANSWER.fullmatch(value)
        if not match:
            return None
        edit = match["edit"] or match["verb"] in {"整理", "改写", "润色", "总结", "梳理"}
        if match["question"] and (edit or not match["round"].startswith("第")):
            return None
        operation = "question" if match["question"] else ("rewrite" if edit else "answer")
    turn = _position(match["round"])
    name = match["name"]
    # Several subjects such as 成绩 and 毕业 start with a valid Chinese surname.
    word = match["topic"]
    if not word and name in _WORDS:
        word, name = name, None
    topic = _WORDS.get(word)
    if name == "查询":
        name = None
    if name and not name_reply(name):
        return None
    if operation == "restore" and not (name or topic or turn and match["round"] not in {"刚才", "刚刚"}):
        return None
    # A relative time word in "回到刚才某人的就业问题" is not an ordinal.
    if turn == -1 and operation == "restore" and (name or topic):
        turn = None
    period = "本学期" if match["period"] == "这学期" else match["period"]
    return SessionQuery(operation=operation, turn=turn, topic=topic, name=name, period=period,
                        metric=_METRICS.get(word), brief=operation == "rewrite" and bool(match["brief"]))
