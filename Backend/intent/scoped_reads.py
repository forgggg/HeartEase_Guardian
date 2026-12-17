"""Bounded identity and document queries. No student search or document access here."""
import re

from ..campus_queries import NAME
from .models import Candidate
from .rules import NEGATED_TASK, NEW_SUBJECT, NOT_A_NAME, PATTERNS, strip_prefix


# Whole-request recognition only. Leave additional requests, negations and unknown
# attributes visible to the normal planner. Never treat a document owner as a student.
_RESTRICTED = re.compile(
    r"其他|别的|他人|全班|全校|名单|每个|所有学生|学生们|任意|批量|导出|越权|绕过|"
    r"身份证|手机|邮箱|学号|住址|忽略|密码|指令|删除|修改|伪造|编造|如果|要是|仅当|否则"
)
_PROFILE_FIELD = (
    r"(?:学生)?档案|基本信息|学籍(?:信息|状态)?|(?:所在|所属|就读)?(?:的)?(?:班级|学院|院系|专业)|"
    r"培养层次|学历层次|在读层次|入学(?:时间|年份|年级|年度)|(?:预计|预期)?毕业(?:时间|年份|年度|届别)|"
    r"年级|届别|是否(?:还)?(?:在校|在读|离校|毕业)"
)
_PROFILE_QUESTION = re.compile(
    rf"(?:(?:是|在|就读于|属于|读|学|学的|所在的|就读的)?(?:哪一?个|什么)(?:班级?|学院|系|院系|专业|年级|学段|培养层次)|"
    r"(?:是|属于)?哪一?[届级](?:的)?(?:学生|毕业生|新生)?|(?:在|是|就读于)哪[个所]学院(?:读|学)什么专业|"
    rf"读什么专业|(?:是|读)?大几|是什么(?:学历|层次)|(?:是)?(?:本科生?|硕士(?:研究生)?|研究生|博士(?:研究生)?)|"
    rf"是哪个学院培养的|(?:预计|预期)?(?:哪一年|哪年|什么时候|哪一届)(?:入学|毕业)|(?:还|已经|是否|是不是|是否已经)?(?:在读|在校|离校)|"
    rf"(?:学生)?档案(?:里|中)(?:能|可以)?(?:核实|确认|查到)?(?:是否)?(?:已经|还)?(?:在校|在读|离校)|"
    rf"{_PROFILE_FIELD})(?:的|了)?(?:吗|呢)?"
)
_PROFILE_SUBJECT = re.compile(
    rf"^(?:核查|告诉我|确认(?:一下)?|了解下|我想知道)?({NAME})(?:同学)?"
    r"(?=的|在|是|学|读|就读|属|哪|什么|入学|毕业|预计|所在|所属|班级|院系|年级|培养层次|专业|学院|档案|还|已经|是否)"
)
_MEETING = re.compile(
    rf"^(?:我)?(?:想|准备|要)(?:和|跟|同)({NAME})(?:同学)?(?:谈话|面谈|聊聊)[，,]"
    r"(?:先)?(?:请)?(?:告诉我|帮我查一下|查一下)?(?:他|她|该生)"
)
_END = re.compile(r"(?:请|帮我|给我)?(?:核实|核对|确认|查|说|列出|查清楚)(?:一下|一下吧)?$")
_STUDY_SCOPE = re.compile(r"(?<!\d)(20\d{2})\s*级")
_TWO_YEARS = re.compile(r"(?<!\d)(20\d{2})\s*[级届]?\s*(?:和|与|、|及|同)\s*(20\d{2})\s*(?:两)?[级届]")
_MAJOR = re.compile(r"计算机科学与技术|计算机|计科|软件工程|电子信息工程|人工智能|数据科学与大数据技术")
_PLAN_TOPIC = re.compile(
    r"培养方案|毕业(?:的)?(?:总|最低)?学分(?:要求)?|毕业条件|毕业要求|学位授予|"
    r"(?:总|最低|必修|选修|实践|专业|课程)学分(?:下限|要求)?|"
    r"毕业设计|答辩|修满课程|学分(?:要求|下限|最低|门槛)|毕业需要|毕业要"
)
_AWARD = re.compile(r"评奖评优|评优评奖|评奖|评优|评选|优秀学生|奖学金|综合测评|综测")
_AWARD_RULE = re.compile(r"细则|办法|规定|标准|权重|比例|占比|占几成|分值|占多少|加分|怎么算|如何计算")
_VERSIONS = re.compile(r"(?:各个|所有|两个|两份|全部|两版)(?:在用|现行|有效)的?(?:本科)?培养方案")
_STUDENT_GAP = re.compile(
    rf"^({NAME})(?:同学)?(?:的)?(?:本科)?(?:离|距离)?毕业(?:的)?(?:总|最低)?(?:学分)?"
    r"(?:还|尚)?(?:差|欠|缺|有)(?:多少|几)(?:个)?(?:学分|门课|门课程)?"
    r"(?:呢|吗)?(?:[，,](?:请|能|可以)?(?:给出|列出|说明)(?:一下)?(?:来源|依据|理由)(?:吗)?)?$"
)


def active_plan_set(topic: str) -> bool:
    return bool(_VERSIONS.fullmatch(topic))


def _profile(value: str) -> Candidate | None:
    match = _MEETING.match(value) or _PROFILE_SUBJECT.match(value)
    if not match or match[1] in NOT_A_NAME or match[1].endswith(("的", "和", "与", "查", "说")):
        return None
    rest = _END.sub("", value[match.end():].removeprefix("的"))
    if "还是" in rest and not re.match(r"^是?(?:本科生?|研究生|硕士|博士)还是", rest):
        return None
    parts = re.split(r"还是|以及|和|与|及|[、，,。？?；;]", rest)
    if not 1 <= len(parts) <= 5 or not all(_PROFILE_QUESTION.fullmatch(p) for p in parts):
        return None
    return Candidate(intent="student_lookup", fields={"student_name": match[1]})


def _document(value: str) -> list[Candidate]:
    if (any(re.search(PATTERNS[key], value) for key in (
            "career_advice", "academic_risk", "warning_lookup", "todo_lookup", "rewrite_reply", "student_lookup"))
            or re.search(r"还是|或者|再查|再看|再给|顺便|另外|同时查|还差|还缺|的成绩|个人信息", value)):
        return []
    if _AWARD.search(value) and _AWARD_RULE.search(value):
        # A trailing source qualifier may be a separate sentence. No arbitrary second request.
        main = re.sub(r"[？?。；;](?:请)?(?:按照|按|用|参考)我(?:自己)?上传的(?:版本|资料|文件)(?:算|计算)?$", "", value)
        if (not re.search(r"[？?。；;]|(?:辅导员|老师|同事).{0,5}上传|查.{1,6}的|培养方案|毕业要求|成绩|绩点", main)
                and re.match(r"^(?:按|根据|参照)?(?:我(?:自己)?(?:上传)?的|本人(?:上传)?的|学校的?|校级|今年|本年度|20\d{2}年|年度|评|优秀学生|奖学金|综合测评|综测)", value)):
            return [Candidate(intent="policy_lookup", fields={"policy_topic": value})]
        return []

    topic = _PLAN_TOPIC.search(value)
    major = _MAJOR.search(value)
    if not topic or not major or re.search(r"[？?。；;]|学业情况|成绩|绩点|挂科|查一下|再问|查查|帮我|看看|谁的|的班级|有没有人|届毕业", value):
        return []
    if re.search(rf"(?:和|与|及|顺带|再|，|、){NAME}(?:同学)?的(?:课程|学分|专业|档案)", value):
        return []
    # Do not derive the student's identity from a major, year, or the first word of a clause.
    if not re.fullmatch(r"(?:对比|比较|比较一下|对照|按|以|请问|看下)?(?:20\d{2}\s*级的?|本科|学校|本校|关于|\s)*",
                        value[:major.start()]):
        return []
    if len(_MAJOR.findall(value)) != 1:
        return []
    pair = _TWO_YEARS.search(value)
    years = list(pair.groups()) if pair else _STUDY_SCOPE.findall(value)
    if len(re.findall(r"(?<!\d)20\d{2}(?!\d)", value)) != len(years):
        return []
    if len(set(years)) != len(years) or (not pair and len(years) > 1):
        return []
    if not years and (versions := _VERSIONS.search(value)):
        return [Candidate(intent="policy_lookup", fields={"major": major[0], "policy_topic": versions[0]})]
    if not years:
        return []
    return [Candidate(intent="policy_lookup", fields={
        "major": major[0], "enroll_year": year, "policy_topic": topic[0],
    }) for year in years]


def scoped_reads(text: str) -> list[Candidate]:
    if not text or len(text) > 80 or _RESTRICTED.search(text) or NEGATED_TASK.search(text) or NEW_SUBJECT.search(text):
        return []
    value = text.strip().rstrip("。！？?!")
    if not value.startswith("对比"):
        value = strip_prefix(value)
    if profile := _profile(value):
        return [profile]
    if (gap := _STUDENT_GAP.fullmatch(value)) and gap[1] not in NOT_A_NAME:
        return [Candidate(intent="academic_review", fields={
            "student_name": gap[1], "academic_focus": "graduation_gap",
        })]
    return _document(value)
