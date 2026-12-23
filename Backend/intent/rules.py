import re
from dataclasses import dataclass
from typing import Literal

from ..campus_queries import CAREER_FRAGMENTS, NAME
from .evidence import canonical_period, projection
from .models import Candidate, Intent, IntentChoice, KnownField, RuleState


@dataclass
class Part:
    text: str
    rule: Candidate | None
    reason: Literal["incomplete", "unknown", "complex", "uncovered", "projection"] | None = None
    choice: IntentChoice | None = None
    remainder: str = ""

    @property
    def state(self) -> RuleState:
        if self.choice or self.reason == "complex":
            return "ambiguous"
        if self.reason:
            return "partial" if self.rule else "unmatched"
        return "complete"


@dataclass(frozen=True)
class RulePlan:
    state: RuleState
    gaps: tuple[int, ...]

    @classmethod
    def assess(cls, parts: list[Part], *, check_projection: bool = True) -> "RulePlan":
        # Apply the same completeness test to whole-message fast paths and split clauses.
        if check_projection:
            for part in parts:
                if (part.rule and part.rule.intent == "academic_review"
                        and not part.rule.fields.get("academic_focus")
                        and part.reason in {None, "incomplete", "uncovered"}
                        and projection(part.text).unresolved):
                    part.reason = "projection"
        # Explicit alternatives require a user decision even when a model is available.
        gaps = tuple(i for i, part in enumerate(parts) if part.state != "complete" and not part.choice)
        states = {part.state for part in parts}
        if not states:
            return cls("unmatched", gaps)
        return cls(states.pop() if len(states) == 1 else "partial", gaps)


def uncovered_goal(text: str, rule: Candidate) -> Part | None:
    """Detect an unparsed coordinated request following an otherwise complete read."""
    if rule.intent not in {"academic_review", "career_advice"} or not rule.fields.get("student_name"):
        return None
    join = re.search(r"还有|以及|并且|同时|和|与|顺带|顺便", text)
    if not join:
        return None
    head, tail = text[:join.start()], text[join.end():].strip("，, ")
    if (len(tail) < 4 or not re.search(PATTERNS[rule.intent], head)
            or _PRESENTATION.fullmatch(tail) or OUTPUT_DETAIL.match(tail)
            or any(m.end() > join.start() for m in re.finditer(PATTERNS[rule.intent], text))
            or NEGATED_TASK.search(tail)):
        return None
    prefix = rule_candidate(head, in_sequence=True)
    if (prefix and prefix.intent == rule.intent
            and prefix.fields.get("student_name") == rule.fields["student_name"]):
        return Part(head, prefix, "uncovered", remainder=tail)
    return None

PATTERNS: dict[Intent, str] = {
    "student_lookup": r"基本信息|档案信息|学籍|学生信息",
    "policy_lookup": r"毕业要求|毕业条件|培养方案|学位授予|(?:(?<!录用)(?<!面试)通知|制度|规定|细则)(?:是什么|有哪些|$)",
    "academic_review": (
        r"学业(?:情况|近况|数据|怎么样|如何|记录|信息|表现|进展|概况|还有哪些不足|$)|学习(?:表现|情况|怎么样|如何|进度)|"
        r"学业跟得上|到课(?:率|情况|记录)|(?:各门)?考试(?:都)?过了没|没过的课|课(?:都)?过了没|课业进度|"
        r"学期(?:小结|表现)|课程表现|修课(?:情况|进展|进度|怎么样|如何)|(?:课程|课|学分)修得(?:如何|怎样|怎么样)|成绩|考试分数|绩点|平均分|均分|出勤|缺勤|考勤|缺课|课都没缺|"
        r"(?:的|讲清|说说|查)学分$|学分(?:拿齐|修够|修满|修读|修得|完成情况|情况|和绩点|够不够|进度|拿全)|(?:学期|已得|已获|应获|修的)学分|"
        r"(?:取得|已修|获得|拿到|修了)(?:了)?(?:多少|几)?个?学分|修读(?:情况|概况|进度)|"
        r"(?:课程|选课|修的课).{0,8}(?:通过|没过|及格)|必修课|补考|重修|挂科"
    ),
    "warning_lookup": (
        r"有(?:学业)?(?:预警|警告)(?:吗|么|没有|了没|没)$|"
        r"(?:预警|学业警告)(?:记录|状态|是怎么触发的|怎么触发|有没有|有哪些|解除|了吗|了没)|"
        r"(?:有没有|是否有|是否收到|有无|已触发|收到|查一下|解除).{0,10}(?:预警(?!风险)|学业警告)"
    ),
    "academic_risk": (
        r"延毕|延迟毕业|(?:能否|能不能|是否能)(?:按时|按期|如期|顺利)?毕业|(?:能|会不会)(?:按时|如期|按期|顺利)毕业|"
        r"(?:学业|毕业|预警)风险|(?:会不会|是否会|会触发|会收到|会被).{0,6}(?:预警|学业警告)"
    ),
    "career_advice": (
        r"就业(?:的?(?:建议|指导|案例|经历|方向|去向|推荐|情况|规划|前景|机会|综合)|$)|求职(?:计划|案例|建议|技能|方向|准备|选择|行动|重点|该怎么准备|情况|规划|$)|"
        r"职业(?:发展)?(?:方向|规划|建议)|校招(?:机会|信息)|实习(?:机会|方向|推荐)|招聘资格|"
        r"(?:保证|确保|一定).{0,14}(?:录用|拿到offer)|"
        r"应聘(?:单位|方向|企业|条件|可以选)|职业选择|求职先选|招聘匹配|推荐(?:单位|工作)|"
        r"(?:可以考虑|合适)的(?:公司|企业|工作)|能去什么样的公司|企业筛选|招聘(?:要求|条件|所需证书)|工作机会|找到工作|能参加的校招|"
        r"(?:能投|可投|适合投|可以投|推荐投递|适合[他她])的?(?:公司|企业|单位)|"
        r"岗位|职位|选岗|招聘(?:单位|信息|企业)|推荐企业|用人单位|找工作|投递|简历|技能记录|"
        r"适合投哪些企业|匹配几家企业|面试|想投.{1,10}(?:工程师|开发|岗)|(?:开发|测试|运维)岗"
    ),
    "todo_lookup": (
        r"待办|待复核|(?:待|等|需要|还要)我(?:处理|审核|复核|办理)|"
        r"(?:尚未|还没|未|没)(?:处理|办理|办完|完成)的?(?:事项|工作|任务|事务)|"
        r"(?:还有|剩下|积压).{0,8}(?:件事|事项|任务).{0,5}(?:没处理|未办|没办)"
    ),
    "rewrite_reply": r"(?:上条|上一条|刚才|上面的|这条|之前那条).{0,12}(?:改写|改成|换成|压缩成|整理|转成)|(?:改写|改成|整理).{0,18}(?:发给学生|上条|上一条)",
}
POLICY_TOPIC = re.compile(r"毕业要求|毕业条件|培养方案|学位授予|[\u4e00-\u9fff]{2,18}(?:(?<!录用)(?<!面试)通知|制度|规定|细则)")
GRADUATION = r"(?:毕业|完成学业|结束学业)"
GAP_AMOUNT = r"[差缺](?:多少|哪些|几)(?:门|项|个)?(?:学分|课程|课|条件)?"
GRADUATION_GAP = re.compile(
    rf"{GAP_AMOUNT}(?:就能|就可以|才能|可以|能|可|达到|满足)?{GRADUATION}"
    rf"|(?:距离|离)?{GRADUATION}(?:之前|前)?(?:还|尚)?{GAP_AMOUNT}"
)
GRADUATION_REFERENCE = re.compile(r"延毕|延迟毕业|(?:按时|按期|如期|顺利|能否|能不能|是否能)毕业|毕业风险")


def risk_focus(text: str) -> str | None:
    """Map a concrete risk question to one bounded read, preserving ordinary grade lookups."""
    if re.search(r"综合(?:学业)?风险|(?:成绩|均分|挂科|学业).{0,10}(?:影响毕业|延毕|毕业风险)", text):
        return "combined"
    if re.search(r"(?:补修|重修).{0,12}(?:赶|来得及|窗口|安排|报名|开课|时间|认定|审核|哪(?:些|几)门|哪些课)|"
                 r"(?:赶|来得及|安排|报名).{0,6}(?:补修|重修)|(?:补修|重修)排期", text):
        return "retake_schedule"
    if GRADUATION_REFERENCE.search(text):
        return "graduation_delay"
    if TIME.search(text) and "必修课" in text and re.search(r"没通过|未通过|没过|挂科|挂了|不及格", text):
        return "required_failures"
    if re.search(r"必修(?:课|课程|学分).{0,12}(?:缺|差|没通过|未通过|没过|挂科|学分|修够|修满|修完|达标|多少|够不够|哪些)|"
                 r"(?:缺|差|多少|哪些).{0,8}必修(?:课|学分)|必修学分", text):
        return "required_gap"
    if re.search(r"(?:连续|连着).{0,8}(?:挂科|挂了|未通过|不及格)|(?:挂科|不及格).{0,4}连续", text):
        return "failure_streak"
    if re.search(r"(?:成绩|均分|平均分).{0,8}(?:趋势|下降|下滑|回落|变化|连续降低)", text):
        return "score_trend"
    return None


YEAR = re.compile(r"(?<!\d)(20\d{2})\s*级")
MAJOR = re.compile(r"([\u4e00-\u9fff]{2,12}?)(?=专业)")
TIME = re.compile(r"本学期|这(?:个|一)?学期|上(?:个|一)?学期|(?<!一)下(?:个|一)?学期|上学年|本学年|在校期间|大学期间|本周|今天|明天|近期")
TODO_STATUS = re.compile(r"待复核|快到期|已完成|待完成")
TRANSITION = re.compile(
    r"[，,、]?\s*(?:然后(?:再)?|接着|以及|顺便|另外(?=查|给|看看|帮)|"
    r"(?<![不别])也(?=查|给(?!我(?:一下|看看|看下)?(?:吧|吗)?$)|看看|想知道)|(?<![不别一合])并(?=查|给|看|推荐)|"
    r"(?<![要用别必不])再(?=查|给|帮|看|评估|研判|判断|分析|做|说|聊|讲|谈)|并(?:且|同时))"
)
SENTENCE = re.compile(r"[；;。！？!?\n]+")
CONDITIONAL_ACTION = re.compile(
    r"^(?:如果|假如|要是|仅当|只有)(?P<condition>.+?)(?:[，,]|才|再|则|就(?=给|查|看|推荐))(?P<action>.+)$"
)
POLICY_RISK_SEQUENCE = re.compile(r"先.*(?:再|然后|接着)|(?:再|然后|接着).*(?:他|她|该生|这位同学)")
NEGATED_TASK = re.compile(r"(?:先不|暂不|不需要|不想|不用|不要|不必|(?<!分)别|取消|不)(?:再)?(?:查|问|看|给|聊|讲|谈|说|分析|做|考虑|推荐|判断)|(?:先|暂时)不问了")
FOLLOW_UP = re.compile(
    r"(?:^(?:那[，, ]?)?(?:请)?(?:为|给|帮|适合)?|(?:可供|适合|帮|给|为|向|据此判断|据此研判|按照这个判断))"
    r"(?P<pronoun>他|她|该生|这个人|这个学生|这位学生|这位同学|这个同学|这名同学|那位同学)(?!们|人)"
)
NEW_SUBJECT = re.compile(r"另(?:外)?(?:一|个|位|名)|其他(?:学生|同学|人)|别的(?:学生|同学)|换(?:个|一)|他们|她们")
ELLIPSIS = re.compile(
    r"^(?:接下来|实际)?(?:本学期|这(?:个|一)?学期|上学期)?(?:的)?(?:能投|可投|适合投|能参加的校招|工作机会|企业筛选|应聘|往届(?:求职|就业)|(?:能)?推荐投递|投简历|"
    r"绩点|学分|成绩|学业|学习情况|课程平均分|课业进度|到课情况|职业选择|可以考虑的公司|能推荐工作|推荐单位|"
    r"找工作|校招|职业(?:发展)?(?:方向|规划)|目标岗位|实习|(?:能不能|能否|能|可以)?(?:推荐|提供|给出).{0,6}(?:岗位|就业|求职|职位|实习)|"
    r"(?:能否|能|可以|能不能)?(?:据此)?(?:确保|保证).{0,12}(?:录用|拿到offer|找到工作)|"
    r"均分|平均分|(?:有|有没有|能写成零)?(?:出勤|缺勤|考勤)|(?:是否存在)?没拿到学分|选课|学期学分|有没有挂科|有没有未通过|就业|求职|适合|有哪些岗位|有哪些往届|"
    r"招聘信息|(?:哪些|哪几个|有几个|每家提供几个)?(?:工作|首选|符合条件的|推荐|招聘)?岗位|一个投递方向)"
)
QUESTION_START = re.compile(
    r"^(?:(?:请|可以|能不能|能否|能)?(?:帮我|给我|麻烦|请问)|请|先|再|然后|接着|只(?=查|看|问)|"
    r"也?(?:谈谈|谈一下|说说|聊聊|介绍一下|概括|总结|聊|讲)|能把|刚才(?=那位同学)|"
    r"看(?:看|一下|下)?|你觉得|查(?:一查|查|看|询|一下|下)?|了解(?:一下)?|分析(?:一下)?|(?:据此)?(?:判断|研判|评估)(?:一下)?|"
    r"(?:刚刚|刚才|上面|前面)(?:提过的|说的|提到的)?(?=这[名个位]|那位|该生)|刚才提到的|另外|我还需要|我需要|同时|分别|给出|帮忙|能给|对照|核(?:实|对)(?:一下)?|评价(?:一下)?|列一下|按班级|两个叫|同名的|"
    r"说(?:一下|说)?|把|将|想知道|想问(?:一下)?|对于|关于|对|给|为|我想|一起看|问(?:一下)?|\s|，|、)+"
)
PAIR = re.compile(rf"^({NAME})(?:同学)?(?:和|与|、)({NAME})(?:同学)?(的.+)$")
MIXED_PAIR = re.compile(rf"(?:他|她|该生)(?:和|与|、){NAME}|{NAME}(?:和|与|、)(?:他|她|该生)")
NAME_BEFORE_TASK = re.compile(
    rf"^({NAME})(?=同学|的|学号|学生编号|上(?:个|一)学期|[被在](?:学业)?预警|打考勤|(?:上|报|读|学)的是|GPA|会不会|会触发|会收到|会被|能不能|能否|毕业|适用|适合|还差|还有|有什么|有没有|有哪些|有延毕|有学业风险|有(?:学业)?(?:预警|警告)|"
    r"应该怎么|来说|做个|能投|能申请|投递|在找工作|哪些工作机会|已修学分|拿到面试|当前|目前|以后|将来|未来|最近|本科进度|学期|在校期间|大学期间|本学期|这(?:个|一)?学期|上学期|是否|今年|现在|可以|怎么样|就业|求职|想找工作|好找工作|找工作|"
    r"连续|综合风险|综合学业风险|重修|补修|必修|有挂科|成绩|绩点|学业|学分|均分|平均分|基本信息|学籍|挂科|预警|收到|有无|推荐岗位|岗位|出勤|缺勤|考勤|"
    r"应聘|这种情况|各门考试|到课情况|读书|写一段(?:面谈|谈话)|最近学习|学习情况|课程|学习成绩|考试分数|一份(?:学业|就业|求职)|"
    r"做学业|整理|是不是|修(?:的课|的学分|了|满)|有几次|在这批|这份|没看到|这个姓名|能(?:查|参考|匹配|达到|找到|被|拿到)|如果|"
    r"匹配|适不适合|想(?:投|做|把)|选岗|筛不出|说(?=.{1,15}简历)|有.{1,10}技能记录|列个|写(?:句|一条)|"
    r"本科(?:生)?(?:还|尚)?[差缺]|还缺|[差缺](?:多少|几)|(?:距离|离)毕业|[，,：:\s]|$)"
)
NAME_MENTION = re.compile(
    rf"(?:适合|对于|给|(?<![列认作分成])为|帮|结合|根据)\s*({NAME})(?=分析(?:课业|学业|成绩|就业)|的|已有的|比较一下|参考|同学|一些|几点|提供|推荐|看看|就业|求职|列出|做学业|[，,：:\s]|$)"
)
NOT_A_NAME = {*CAREER_FRAGMENTS, "和学习", "毕业总", "毕业", "毕业的", "计科", "计算机", "学生", "同学", "学号", "姓名", "本科生", "研究生", "班上", "全班", "全校", "全国",
              "他", "她", "本人", "成绩", "成绩单", "均分", "平均分", "符合", "符合条件", "符合要求", "个人", "个同学", "这个人", "这个同学", "这个", "他本人", "她本人", "这位同学", "该生", "这个学生", "这位学生", "这名同学", "那位同学", "他们", "她们"}
GRADUATION_AMBIGUITY = IntentChoice(
    options=["policy_lookup", "academic_risk"],
    option_fields={"policy_lookup": {"policy_topic": "毕业要求"}, "academic_risk": {"risk_type": "graduation_delay"}},
)

QUESTIONS: dict[KnownField | str, str] = {
    "student_name": "请问是哪位同学？提供姓名即可。",
    "policy_topic": "想查哪项制度或培养要求？",
    "policy_scope": "想查哪位同学适用的毕业要求，或哪个年级和专业的培养方案？",
    "reply_reference": "请说明要改写本会话中的哪条答复。",
}


CORRECTION = re.compile(
    r"^(?:不对[，,]?)?(?:刚才.{0,8}说错了|说错了|更正(?:一下|为)?|改(?:成|为|查)|换成|换作|我是问)[，,：:\s]*"
)


def corrected_text(text: str) -> str:
    prefix = CORRECTION.match(text)
    return text[prefix.end():].removeprefix("是") if prefix else text


def strip_prefix(text: str) -> str:
    return QUESTION_START.sub("", text.strip())


def choice_parts(text: str) -> tuple[str, str] | None:
    match = CONDITIONAL_ACTION.match(text) or re.fullmatch(r"(.+?)(?:还是|或者)(.+)", text)
    return match.groups() if match else None


def conditional_choice(text: str) -> IntentChoice | None:
    """A choice or conditional follow-up is not permission for two independent reads."""
    parts = choice_parts(text)
    if not parts:
        return None
    condition, action = parts
    first = rule_candidate(condition, in_sequence=True)
    second = rule_candidate(action, in_sequence=True)
    if not first or not second or first.intent == second.intent:
        return None
    names = {c.fields["student_name"] for c in (first, second) if "student_name" in c.fields}
    return IntentChoice(options=[first.intent, second.intent],
                        option_fields={first.intent: first.fields, second.intent: second.fields},
                        student_name=next(iter(names)) if len(names) == 1 else None)


# A request for the date or format of the preceding evidence has no independent data source.
EVIDENCE_DETAIL = re.compile(r"^(?:这些|该|这批)?(?:记录|资料|数据)(?:的)?(?:更新到|更新时间|日期|截止到)")
OUTPUT_DETAIL = re.compile(r"^(?:请)?(?:帮我|给我|给他|给她)?(?:写(?:段|成|句)|列.{0,5}能做的事|用.{1,3}行|整理成|标明日期)")


# Standalone presentation requests can follow a question/transition. Match the
# entire clause so additional data requests remain visible to the planner.
_PRESENTATION = re.compile(
    r"(?:请)?(?:帮我?)?(?:看看|瞅|看|瞧|核对)(?:一?眼|一下|下)|"
    r"(?:请)?(?:(?:只)?用[一两二三四五1-5](?:句(?:话)?|条|点)(?:说清楚|回答|说明)?|"
    r"把(?:事实和建议|建议和事实|事实与判断)分开(?:说|列出)?|(?:简短)?说一下(?:判断)?依据|"
    r"(?:写|指出|列出)(?:一个|两点)需要补强的点|(?:材料|资料|记录)(?:中)?没有的就(?:留空|不写)|"
    r"还缺什么(?:材料|依据)|(?:别|不要)(?:保证|承诺)录用)|"
    r"(?:请)?(?:说明(?:一下)?(?:理由|原因|依据)|注明(?:依据|出处)|哪些条件需要(?:再)?问(?:学生|本人|学生本人)|"
    r"(?:帮我|给我|给[他她]|给)?(?:写|列|整理|给出)?(?:一份|一个|[一二两三四五1-5](?:条|点))?"
    r"(?:简短的?|有依据的?|下周的?)?(?:行动清单|行动建议|谈话提纲|面谈提纲|说法|点建议吗))"
)


# A formatting request has no new subject. Only remove a closed, trailing expression
# from the routing copy. The answer composer always receives the entire approved text.
_FORMAT_TAIL = re.compile(
    r"[，,](?:请)?(?:给我|帮我|整理成|写成)(?:一份|几条|[一二两三四五1-5]条)?(?:面谈|谈话)(?:建议|提纲|要点)$"
)
_DOMAIN = r"学业(?:情况|表现)?|学习(?:表现|成绩|情况)|就业(?:建议|推荐|方向)?|求职(?:建议|方向)?"
_DOMAIN_FIRST = re.compile(
    rf"(?:请)?(?:从|按|按照)({_DOMAIN})(?:和|与|、)({_DOMAIN})(?:两个)?(?:方面|角度)"
    rf"(?:分别)?(?:分析|介绍|评价|总结)(?:一下)?({NAME})(?:同学)?"
)


def split_parts(text: str) -> list[str]:
    parts = []
    for sentence in SENTENCE.split(text):
        sentence = _FORMAT_TAIL.sub("", sentence.strip())
        if parts and (_PRESENTATION.fullmatch(sentence) or (
                sentence == "还缺什么" and re.search("依据|证据|材料", parts[-1]))):
            continue
        if parts and EVIDENCE_DETAIL.match(sentence) and not any(re.search(p, sentence) for p in PATTERNS.values()):
            parts[-1] += "，" + sentence
        elif conditional_choice(sentence):
            parts.append(sentence)
        else:
            parts.extend(split_sentence(sentence))
    return parts


def coordinated_reads(text: str) -> tuple[str, str] | None:
    """Split only two positive, independently recognizable predicates, never a condition or context."""
    if (sum(text.count(c) for c in "和与、及") > 5
            or NEGATED_TASK.search(text) or NEW_SUBJECT.search(text)
            or re.search(r"如果|假如|只有|要是|才查|还是|或者|结合|根据|参考|基于|影响|比较|对比|改写|上条|上一条", text)):
        return None
    for link in re.finditer(r"和|与|、|(?<!涉)及(?!格)", text):
        first, rest = text[:link.start()], text[link.end():]
        left = rule_candidate(first, in_sequence=True)
        right = rule_candidate(rest, in_sequence=True)
        if (left and right and left.intent != right.intent
                and {left.intent, right.intent} <= {"academic_review", "career_advice", "warning_lookup"}
                and (right.fields.get("student_name") or right.use_subject or continues_student(rest)
                     or right.intent == "warning_lookup")):
            return first, rest
    return None


def split_sentence(text: str) -> list[str]:
    # Two explicitly ordered reads under one named interview outline. Do not
    # infer a second read from a condition, comparison or open-ended free text.
    outline = re.fullmatch(
        rf"(?:请)?(?:为|帮|给)({NAME})(?:同学)?(?:做|写|准备)(?:个|一份)?(?:面谈|谈话)(?:提纲|要点|建议)"
        r"[，,]先(?:讲|说|看)([^，,]{2,15})[，,]再(?:讲|说|看)([^，,]{2,15})", text,
    )
    if outline and outline[1] not in NOT_A_NAME:
        topics = outline.groups()[1:]
        if (all(re.fullmatch(r"(?:这学期|本学期|上学期)?(?:学业|成绩|学分|绩点|学业情况)|"
                             r"(?:适合的|能投的|推荐的)?(?:岗位|就业方向|求职方向|就业建议)", t) for t in topics)
                and len({bool(re.search("学业|成绩|学分|绩点", t)) for t in topics}) == 2):
            return [outline[1] + "的" + topic for topic in topics]
    parts = []
    for clause in TRANSITION.split(text):
        part = clause.strip("，, ")
        if not part or (parts and _PRESENTATION.fullmatch(part)):
            continue
        pair = PAIR.fullmatch(strip_prefix(part))
        if pair and not NEGATED_TASK.search(part) and not re.search(r"[，,]|对比|比较|分别", part):
            # Expand only explicit subjects with shared predicates. Keep each student's reads together.
            shared = coordinated_reads(pair[1] + pair[3])
            if shared and not stated_name(shared[1]) and not refers_to_student(shared[1]):
                for name in (pair[1], pair[2]):
                    parts.extend((name + shared[0][len(pair[1]):], name + "的" + shared[1]))
                continue
            query = rule_candidate(pair[1] + pair[3], in_sequence=True)
            if query and query.intent in {"academic_review", "career_advice"}:
                parts.extend((pair[1] + pair[3], pair[2] + pair[3]))
                continue
        # A domain-first request has a single trailing name and two explicit read targets.
        summary = _DOMAIN_FIRST.fullmatch(part)
        if summary and summary[3] not in NOT_A_NAME:
            domains = ["学业" if label.startswith("学") else "就业" for label in summary.groups()[:2]]
            if len(set(domains)) == 2:
                parts.extend(summary[3] + "的" + domain + "情况" for domain in domains)
                continue
        if reads := coordinated_reads(part):
            parts.extend(reads)
            continue
        first, separator, rest = part.replace(",", "，").partition("，")
        if (separator and re.fullmatch(
                r"(?:请)?(?:附上?|列出|注明)(?:学分|学业|成绩)(?:记录|信息)?(?:与|和)(?:招聘|岗位)"
                r"(?:信息|记录)?的?(?:更新)?(?:时间|日期)", rest)
                and (query := rule_candidate(first, in_sequence=True)) and query.fields.get("student_name")
                and query.intent in {"academic_review", "career_advice"}
                and not re.search("如果|假如|要是|只有|还是|或者", first)):
            # Both data dates require a read, anchored to this clause's explicit student.
            other = "学业记录" if query.intent == "career_advice" else "招聘信息"
            parts.extend((first, query.fields["student_name"] + "的" + other))
        elif separator and _PRESENTATION.fullmatch(rest) and not NEGATED_TASK.search(first):
            parts.append(first)
        elif separator and (NEGATED_TASK.search(first) or NEGATED_TASK.search(rest)):
            parts.extend((first, rest))
        elif (separator and not NEGATED_TASK.search(part)
              and (left := rule_candidate(first, in_sequence=True))
              and (right := rule_candidate(rest, in_sequence=True))
              and left.intent in {"academic_review", "career_advice", "student_lookup"}
              and right.intent in {"academic_review", "career_advice", "student_lookup"}
              and not re.search(r"结合|根据|参考|基于|如果|假如|要是|只有", first)):
            parts.extend((first, rest))
        elif (separator and not OUTPUT_DETAIL.match(rest) and not re.search(r"如果|假如|要是|只有|结合|根据|参考|基于", first)
              and rule_candidate(first, in_sequence=True)
              and re.match(r"(?:请|再|还|也|并|同时)*(?:帮|看|查|问|给|分析|判断|说说|了解|告诉|结合|另外|还有哪些事|他|她|该生)", rest)):
            parts.extend((first, rest))
        else:
            parts.append(part)
    return parts


MEETING_TOPICS = re.compile(
    r"(?:请)?从(?:本学期|这学期|上学期)?(?:学业|学习|成绩)[、和与]"
    r"(?:招聘|求职|就业)(?:两个)?(?:方面|角度)(?:分别)?(?:给出|提)?(?:具体)?建议"
)


def _leading_name(text: str) -> re.Match | None:
    value = strip_prefix(text)
    if value.startswith("那") and NAME_BEFORE_TASK.match(value[1:]):
        value = value[1:]
    # 从本学期、从上学期 and 从这学期 start with a preposition, not a surname.
    if re.match(r"从(?:本|上|下|这(?:个|一)?)(?:学期|学年|周)", value):
        return None
    return NAME_BEFORE_TASK.match(value)


def stated_name(text: str) -> str | None:
    text = corrected_text(text)
    # An introductory clause may contain a pronoun before the actual named query.
    first, comma, rest = text.replace(",", "，").partition("，")
    # A named addressee is the subject only in a bounded, single-student frame.
    frame = re.fullmatch(
        rf"(?:请)?(?:帮我向|我想替|我想和|我要和|我要跟|我想跟)({NAME})(?:同学)?(?:聊聊|解释|问一句|谈话|面谈)", first,
    )
    if (frame and comma and frame[1] not in NOT_A_NAME and not NEW_SUBJECT.search(rest)
            and (MEETING_TOPICS.fullmatch(rest) or re.fullmatch(
                r"(?:请)?(?:他|她|该生)(?:还有(?:没有|没过的|未通过的)(?:课|课程|学分)(?:吗|呢)?|"
                r"(?:这种情况)?找工作(?:有多大把握|困难吗|难不难))", rest,
            ))):
        return frame[1]
    if comma and not any(re.search(pattern, first) for pattern in PATTERNS.values()):
        match = _leading_name(rest)
        if match and match[1] not in NOT_A_NAME:
            return match[1]
    meeting = re.match(rf"^(?:我想|我要|准备)(?:和|同)({NAME})(?:同学)?(?:谈话|面谈)[，,]", text)
    if (meeting and meeting[1] not in NOT_A_NAME
            and re.fullmatch(r"(?:请)?(?:分别)?(?:整理|看看|查一下|查查|列出)?(?:他|她|该生)的?"
                             r"(?:本学期|这学期|上学期)?(?:学业情况|成绩|均分|绩点|学分|岗位|就业建议)", rest)):
        return meeting[1]
    if FOLLOW_UP.match(strip_prefix(text)):
        return None
    match = _leading_name(text) or NAME_MENTION.search(text)
    return match[1] if match and match[1] not in NOT_A_NAME else None


def competing_subject(text: str, anchor: str) -> bool:
    """A second named student must not inherit the first student's fields."""
    if NEW_SUBJECT.search(text) or MIXED_PAIR.search(text):
        return True
    for prefix in re.finditer(r"(?:和|与|、|，|,|给|为|证明|说明|推断|帮|比较|对比)\s*", text):
        match = _leading_name(text[prefix.end():])
        if match and match[1] != anchor and match[1] not in NOT_A_NAME:
            return True
    return False


def student_reference(text: str) -> str | None:
    if NEW_SUBJECT.search(text) or MIXED_PAIR.search(text):
        return None
    references = {m["pronoun"] for m in FOLLOW_UP.finditer(strip_prefix(text))}
    return next(iter(references)) if len(references) == 1 else None


def refers_to_student(text: str) -> bool:
    return student_reference(text) is not None


def continues_student(text: str) -> bool:
    return not NEW_SUBJECT.search(text) and bool(ELLIPSIS.match(strip_prefix(text)))


def name_reply(text: str) -> str | None:
    value = re.sub(r"^(?:是|学生叫|我指的是|姓名是)[：:\s]*", "", text.strip("。！ ！"))
    value = value.removesuffix("同学")
    if re.fullmatch(NAME, value) and value not in NOT_A_NAME:
        return value
    return None


def stated_scope(text: str) -> dict[KnownField, str]:
    fields: dict[KnownField, str] = {}
    if year := YEAR.search(text):
        fields["enroll_year"] = year[1]
    suffix = text[year.end():] if year else strip_prefix(text)
    suffix = suffix.lstrip("的 、")
    if major := MAJOR.match(suffix):
        fields["major"] = major[1]
    elif "计科" in suffix:
        fields["major"] = "计科"
    elif "计算机科学与技术" in suffix:
        fields["major"] = "计算机科学与技术"
    return fields


def rule_candidate(text: str, *, in_sequence: bool) -> Candidate | None:
    if NEGATED_TASK.search(text):
        return None
    matches = {intent for intent, pattern in PATTERNS.items() if re.search(pattern, text)}
    graduation_gap = GRADUATION_GAP.search(text)
    if graduation_gap:
        matches.add("academic_review")
    if matches <= {"academic_review", "academic_risk"} and risk_focus(text):
        matches = {"academic_risk"}
    if "rewrite_reply" in matches and not in_sequence:
        # The topic of the quoted or referenced answer does not launch another business task.
        matches = {"rewrite_reply"}
    if matches == {"academic_review", "career_advice"} and re.search(
        r"(?:结合|根据|基于).{0,18}(?:成绩|绩点|学分|考勤|出勤).{0,10}(?:给|推荐|分析|提供)", text
    ):
        matches.discard("academic_review")
    if "todo_lookup" in matches and re.search(r"待复核|(?:等|待|需要)我(?:复核|审核)", text):
        matches.discard("warning_lookup")
    if matches == {"academic_risk", "warning_lookup"} and re.search(
        r"(?:会不会|是否会|会)(?:被|收到|触发)(?:学业)?(?:预警|警告)(?!记录)", text
    ):
        matches.discard("warning_lookup")
    if matches == {"academic_risk", "academic_review"} and re.search(r"因为|由于", text):
        matches.discard("academic_review")
    if len(matches) != 1:
        return None
    intent = matches.pop()
    fields: dict[KnownField, str] = {}
    if intent in {"student_lookup", "policy_lookup", "academic_review", "warning_lookup", "academic_risk", "career_advice"}:
        if name := stated_name(text):
            fields["student_name"] = name
    if intent == "policy_lookup":
        fields.update(stated_scope(text))
        if topic := POLICY_TOPIC.search(text):
            fields["policy_topic"] = topic[0]
    if intent == "academic_review" and graduation_gap:
        fields["academic_focus"] = "graduation_gap"
    if intent in {"todo_lookup", "academic_review", "warning_lookup", "academic_risk"} and (period := TIME.search(text)):
        fields["time_range"] = canonical_period(period[0])
    if intent == "todo_lookup":
        if status := TODO_STATUS.search(text):
            fields["todo_status"] = status[0]
        if "预警" in text:
            fields["todo_type"] = "预警"
    return Candidate(intent=intent, fields=fields, use_subject="student_name" not in fields and refers_to_student(text))
