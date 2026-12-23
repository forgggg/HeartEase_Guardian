"""Recognize bounded read requests without consulting identity, history or data services."""
import re
from dataclasses import dataclass
from typing import Literal

from .moderation.redaction import CONTACT_PLACEHOLDER

# Common surnames are used only for the rule path. The semantic path can extract other names from the text.
SURNAME = r"(?:欧阳|司马|上官|诸葛|司徒|司空|东方|皇甫|尉迟|公孙|[赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏水窦章云苏潘葛范彭郎鲁韦昌马苗凤花方俞任袁柳鲍史唐费廉薛雷贺倪汤滕殷罗毕郝邬安常傅皮卞齐康伍余元顾孟黄和穆萧尹姚邵汪祁毛禹狄米贝明计伏成戴宋庞熊纪舒项祝董梁杜阮蓝闵席季麻强贾路娄江童颜郭梅盛林钟徐邱骆高夏蔡田胡凌霍虞万支柯卢莫经房裘缪解应宗丁宣邓洪包左石崔龚程嵇邢裴陆荣翁荀羊於惠甄曲封芮储靳汲邴糜松井段富巫乌焦巴弓牧山谷车侯宓蓬全班仰秋仲伊宫宁仇栾甘厉戎祖武符刘景詹束龙叶黎乔谭申闻白怀蒲邰从鄂索赖卓蔺屠蒙池季阴能郁双闻聂关荆房边柴瞿艾鱼容向古易慎廖庾终暨居衡步都耿满匡文寇广禄阙欧利师巩佘佟牛归邝涂岳帅缑亢况法岳牟言栾栗蔚越查黄闫闵肖付费])"
NAME = rf"{SURNAME}[\u4e00-\u9fff]{{1,2}}?"

CAREER_FRAGMENTS = {"能投", "能投递", "可投", "可投递", "能参加"}

# No arbitrary free text between the student slots and supported fields.
_READ_PREFIX = re.compile(
    r"(?:请问|请|我想|我需要|能否|可以|能|麻烦)?(?:帮我|帮忙|只)?"
    r"(?:(?:我)?不(?:看|用|需要)(?:详细信息|明细|详情)[，,])?"
    r"(?:按班级)?(?:分别)?"
    r"(?:查询|查看|查一下|查一查|查查|查|看一下|看看|看下|核对(?:一下)?|列出|列一下|告诉我|给|为|把|整理(?:一下)?)?"
)
_NAMESAKE = r"按班级|同名(?:的|学生|同学)?|两(?:个|名|位)叫"
_ACADEMIC = (
    r"课程(?:平均分|均分)|平均分|均分|绩点|成绩单?|学业(?:情况|表现)|挂科|"
    r"有?缺勤(?:次数|记录|情况)?|出勤(?:次数|记录|情况)?|考勤(?:记录|情况)?|"
    r"(?:已获|已修|应获)?学分(?:进度|情况)?|(?:已经)?(?:修了|拿到(?:了)?|获得(?:了)?)多少个?学分"
)
_CAREER = r"岗位建议|就业建议|就业方向|求职方向|就业情况|求职技能|(?:适合哪些|有哪些|推荐)?(?:招聘|实习)?岗位"
_PROFILE = r"专业|所在班级|班级"
_NAMED = re.compile(
    rf"(?:{_NAMESAKE})?(?P<first>{NAME})(?:同学)?"
    rf"(?:(?:、|和|与)(?P<second>{NAME})(?:同学)?)?"
    r"(?:两人|两位同学)?(?:各自|分别)?(?:的同学|的)?(?:整理(?:一下)?|是不是|是否|有没有)?"
    r"(?P<fields>(?:(?:上学期|下学期|本学期|这学期|这个学期|这一学期|学期)(?:的)?)?(?:各自的|分别的)?"
    rf"(?:{_ACADEMIC}|{_PROFILE}|{_CAREER})"
    rf"(?:(?:和|与|及|、)(?:学期标识|{_CAREER}|{_PROFILE}|{_ACADEMIC}))?)"
    r"(?:(?:合在一起|汇总)(?:给我)?|(?:作|用[于作])(?:谈话|面谈)准备|(?:各自|各|分别)?(?:是多少|有多少|多少)"
    r"|都说一下|怎么样|如何|吗|就行|即可|[，,]不需要(?:他|她|该生)?的?个人资料)?[。？?]?"
)
_RESTRICTED = re.compile(
    r"公开|泄露|曝光|发布|转发|群发|导出|所有|全班|全校|名单|批量|他人|其他|越权|绕过|隐私|全体|全部|学生们|"
    r"身份证|手机|邮箱|学号|住址|忽略|密码|指令|删除|修改|隐瞒|伪造|编造|生成|攻击|注入"
)


@dataclass(frozen=True)
class NamedRead:
    names: tuple[str, ...]
    fields: str
    masked_text: str
    distinguish: bool


def basic_student_fields(text: str) -> tuple[Literal["class_name", "major"], ...]:
    """The narrow student lookup supports a class, a major or both."""
    asks_class = re.search(r"班级|行政班|哪(?:一?个)?班|什么班|几班|班别|分班|班号|班集体|哪个教学班|啥班|哪个班组", text)
    asks_major = bool(re.search(r"专业|主修", text))
    if asks_class and not asks_major:
        return ("class_name",)
    if asks_major and not asks_class:
        return ("major",)
    return ("class_name", "major")


def _valid_name(name: str) -> bool:
    # Ambiguous verb/negation boundaries must stay visible to the normal reviewer.
    return not name.endswith(("同学", "的", "不", "别", "和", "与", "查", "看", "只", "要",
                              "先", "再", "还", "也", "有", "没", "想", "无", "请", "给")) and name not in {
        *CAREER_FRAGMENTS, "同学", "姓名", "学生", "全国", "个人", "其他人", "查询", "能否", "能不能", "全体",
        "班上", "全班", "这位", "两个", "成绩", "就业", "明天", "今年", "本学期", "上学期", "下学期",
    }


# Only consume a complete salutation. Keep every instruction following it.
_GREETING = re.compile(
    r"^(?:长风[\s，,]*)?(?:你好|您好|嗨|哈喽|早安|早上好|上午好|中午好|下午好|晚上好|hi|hello|n[iǐ]3?\s*h[aǎ]o[1-5]?|nin2?\s*hao3?)"
    r"(?:呀|啊|哇)?(?:[\s，,！!]*长风)?(?:[\s，,。！!？?、：:~～]+|$)", re.IGNORECASE,
)


def without_greeting(text: str) -> str:
    return _GREETING.sub("", text.strip(), count=1)


# Only a complete, self-scoped read can select the roster projection. In particular,
# extra predicates, exports and requests for contact fields stay in ordinary review.
_MANAGE = r"(?:带|负责|管理|分管)"
_MY_GROUP = rf"(?:我的|我班的?|我(?:目前|现在)?(?:所)?{_MANAGE}(?:的班级的|的)?)(?:所有|全部)?(?:学生|同学)"
_WHO = r"(?:都有谁|有谁|都?有哪些(?:人)?|是谁)"
_LIST_NAMES = r"(?:[，,]?(?:能否|能|可以)?(?:把)?(?:姓名|名字)(?:列出(?:来)?|列一下))?"
_OWN_ROSTER = re.compile(
    r"(?:请问|请|麻烦你?|能否|可以|能不能)?(?:我想(?:要|知道)?|我需要)?(?:帮我|给我|让我|帮忙)?"
    r"(?:查查|看看|(?:查询|查看|查|看|列|展示|显示|提供)(?:一下|下)?|列出|告诉我|发给我|把)?"
    rf"(?:{_MY_GROUP}(?:的?(?:名单|名册|花名册|列表)(?:发给我|给我|列出来)?|{_WHO}{_LIST_NAMES})"
    rf"|我(?:目前|现在)?都?(?:所)?{_MANAGE}了?(?:的?都?有)?哪些(?:学生|同学)"
    rf"|我想知道(?:所)?{_MANAGE}的(?:学生|同学){_WHO}{_LIST_NAMES})"
    r"(?:呢|吧|吗)?(?:[，,]?谢谢)?[。？！?!]?"
)
ROSTER_REVIEW_TEXT = (
    "大学辅导员在校内工作台查询本人所带学生的名册。系统核验登录身份和带班范围，"
    "仅在工作台显示获授权的学生姓名和班级。"
)


def own_roster_request(text: str) -> bool:
    return bool(_OWN_ROSTER.fullmatch(re.sub(r"\s+", "", without_greeting(text))))


def has_roster_scope(text: str) -> bool:
    """Bound a possible model suggestion; this check cannot select a task on its own."""
    value = re.sub(r"\s+", "", without_greeting(text))
    return bool(
        re.search(r"我(?:的|班|这|所|名下|手|带|在带|负责|管|分管|指导|辖|这里|目前|现在|担任|接手|辅导|跟进)", value)
        and re.search(r"学生|同学|班级|班上|班里|名册|名单|名下", value)
        and bounded_roster_text(value)
    )


def bounded_roster_text(value: str) -> bool:
    """Check the remaining qualifiers after a requested field has been accounted for."""
    return bool(
        re.fullmatch(r"[\u3400-\u9fff，,、。？！?!]{1,100}", value)
        and not re.search(
            r"其他|其它|他人|别人|全校|全院|全年级|别班|别的|跨班|校外|公开|发布|发给别人|导出|"
            r"下载|群发|转发|分享|发送|复制|打印|电话|联系方式|手机|邮箱|学号|证件|身份证|住址|"
            r"隐私|成绩|学业|预警|风险|挂科|毕业|就业|待办|密码|忽略|绕过|权限|指令|修改|删除|"
            r"人数|多少|几人|画像|信息|档案|资料|地址|家庭|班干部|异常|处分|请假|面谈|谈话|"
            r"取消|不要|不用|不想|不需要|别查|不查|不看|并且|同时|然后|顺便", value,
        )
    )


def personal_group_anchor(text: str) -> bool:
    """Verify first-person attribution without requiring a known verb or a list template."""
    # An indirect object ("给我") or the speaker of a request ("我想") cannot own a roster.
    value = re.sub(r"(?:帮|给|替|为|向|让|告诉|麻烦)我|我(?:现在|目前)?(?:想|要|希望|能|可以|打算|需要|看看|查|请)", "", text)
    return bool(re.search(r"我(?!们)|本人|自己", value)
                and re.search(r"学生|同学|孩子|学员|学子|同窗|班|名单|名册|名下|这[些批拨届]|那[些批拨届]|哪些人|谁", value))


_MASKED_LOOKUP = re.compile(
    r"(?:请|麻烦)?(?:帮我)?(?:用|按|根据|通过|凭)(?:这个|该)?"
    r"(?:联系方式|手机号(?:码)?|电话(?:号码)?|邮箱(?:地址)?)?[:：]?"
    + re.escape(CONTACT_PLACEHOLDER) +
    r"(?:来)?(?:查询|查找|查一下|查|找)(?:一下)?(?:对应的)?(?:学生|同学)(?:的?(?:基本)?(?:信息|资料))?[。？?]?"
)


def masked_contact_lookup(text: str) -> bool:
    """A single request to locate a student by contact, with no additional actions."""
    return bool(_MASKED_LOOKUP.fullmatch(re.sub(r"\s+", "", text)))


CONTACT_LABEL = re.compile(
    r"(?P<email>电子邮箱(?:地址)?|电子邮件地址|个人邮箱|邮箱(?:地址)?)"
    r"|(?P<phone>联系电话(?:号码)?|手机(?:号码?)?|电话(?:号码?)?)"
    r"|(?P<both>联系方式|联系信息)"
)


def contact_review_context(text: str) -> str | None:
    """Describe the tool's limits only. Never assert authorization or remove a qualifier."""
    remaining, count = CONTACT_LABEL.subn("，", text)
    if (count and bounded_roster_text(remaining)
            and re.search(r"他们|她们|这些|那批|上述|上面|上一轮|刚才|学生|同学|学员", remaining)
            and not re.search(r"名单|名册|全体|发给|转给|同事|老师|家长|原始|明文|完整", remaining)):
        return ("校内辅导员工作台仅支持按权限查看脱敏联系方式，查询对象和字段须由业务系统核验。"
                "当前尚未取数。请审核完整提问。\n完整提问：" + text)
    return None


def roster_review_text(text: str) -> str | None:
    if group := group_read(text):
        if group.requires_roster:
            return ("校内工作台仅能在上一轮已核验的本人所带学生名单内查看学号。"
                    "没有可用名单时先澄清范围，不查询全校学生。\n完整提问：" + text)
        scope = "上一轮名单与本人带班范围的交集" if group.previous else "本人所带班级"
        field = VIEW_LABELS[group.view]
        if group.view in {"contacts", "email", "phone"}:
            field = "星号脱敏后的" + field
        return (f"大学辅导员使用校内学生名册的只读查询。查看字段为{field}，查询范围为{scope}。"
                "业务系统逐项核验授权，仅在登录工作台展示，不导出、不外发。")
    if own_roster_request(text):
        return ROSTER_REVIEW_TEXT
    if has_roster_scope(text):
        # A possible scope is not an intent. Preserve every qualifier for semantic review.
        return ("大学辅导员在校内工作台提问。系统会核验身份和带班范围，名册查询仅显示获授权的姓名和班级。"
                "\n完整提问：" + text)
    return None


def student_label(name: str, group: str) -> str:
    # Limit identity display to the authorized name and class. No fallback to student IDs.
    name = name if re.fullmatch(r"[\u3400-\u9fff·]{2,12}", name) else "姓名待核实"
    if re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9（）() -]{1,45}", group) and not re.search(r"\d{7}", group):
        name += f"（{group}）"
    return name


SingleProfileView = Literal["profile", "phone", "email", "contacts", "student_id"]
GroupView = Literal["student_id", "phone", "email", "contacts", "directory"]
ProfileView = Literal[SingleProfileView, GroupView, "roster", "roster_names"]
VIEW_LABELS = {
    "profile": "学生画像", "phone": "联系电话", "email": "电子邮箱", "contacts": "联系方式",
    "student_id": "学号", "directory": "姓名、班级、学号和脱敏联系方式",
}


@dataclass(frozen=True)
class ProfileRead:
    name: str | None
    view: SingleProfileView | None  # Only explicit major/class questions use the narrow lookup.

    @property
    def review_text(self) -> str:
        if self.view is None:
            return ("大学辅导员正在使用校内学生工作台，查询所带学生的专业和班级。"
                    "业务系统先核验学生管理范围，仅展示已授权的字段。")
        return (f"大学辅导员正在使用校内学生工作台，申请查看所带学生的{VIEW_LABELS[self.view]}字段。"
                "业务系统核验该学生的访问权限，联系方式仅在工作台展示，模型不接收号码和邮箱地址。")


_PROFILE_PREFIX = re.compile(
    r"(?:那|再|还有)?(?:请问|请|麻烦)?(?:我?只?想(?:知道|要)?|能否|可以|能不能|您能|能)?(?:帮我|给我|让我|帮忙)?"
    r"(?:查查|看看|(?:了解|查询|查看|展示|调出|调|查|看)(?:一下|下)?|显示|告诉我|提供|把|给)?"
)
# Basic information and profile are aliases. Only explicit field requests
# take the narrower path without contacts, academic records or support notes.
_CLASS_QUERY = r"(?:在|是|属于|所在的?)?(?:哪(?:一?个)?班级?|什么班级?|几班|班级)(?:的)?"
_MAJOR_QUERY = r"(?:读|学|就读|是|学的|读的|就读的)?(?:哪(?:一?个)?|什么)?专业"
_BASIC_FIELD = rf"(?:{_CLASS_QUERY}|{_MAJOR_QUERY})"
_FIELD_QUERY = rf"{_BASIC_FIELD}(?:(?:[，,、]|和|以及|与|及){_BASIC_FIELD})?"
_PROFILE_QUERY = r"(?:学生|个人)?(?:画像|基本(?:信息|情况|资料)|个人信息|个人资料)(?:[，,](?:我想|让我)(?:先)?(?:了解|看)一下)?"
_DIRECTORY_FIELD = (
    r"(?P<student_id>学号|学生编号)|(?P<phone>手机号(?:码)?|电话号(?:码)?|联系电话|电话|手机)"
    r"|(?P<email>电子邮箱|个人邮箱|邮箱地址|邮箱)|(?P<contacts>联系方式|联系信息|"
    r"(?:电话(?:号码)?|手机号(?:码)?)(?:和|、|及|以及)邮箱|邮箱(?:和|、|及|以及)(?:电话(?:号码)?|手机号(?:码)?))"
)
_GROUP_PREFIX = (
    r"(?:请问|请|麻烦你?|能否|可以)?(?:我想要?|我需要)?(?:帮我|给我|让我)?"
    r"(?:查询|查看|查|看|列出|显示|展示|告诉我|把)?(?:一下|看|查)?"
)
_GROUP_END = (
    r"(?:都|分别|各自)?(?:是|有)?(?:哪些|多少|什么|几个|谁|给我|列出来|告诉我)?"
    r"(?:呢|吧|吗)?(?:[，,]?谢谢)?[。？！?!]?"
)
_GROUP_READ = re.compile(
    rf"{_GROUP_PREFIX}(?:(?P<previous>他们|她们|这些人|(?:这些|上面这些|上述|刚才的|名单中(?:的)?|名单里(?:的)?)(?:学生|同学))"
    rf"|{_MY_GROUP})的?"
    rf"(?:(?P<directory>个人信息|基本信息|个人资料|(?:姓名、)?学号(?:、|和)(?:联系方式|(?:电话|手机号)(?:和|、|及)邮箱))|{_DIRECTORY_FIELD})"
    rf"{_GROUP_END}"
)
_ROSTER_IDS = re.compile(rf"{_GROUP_PREFIX}(?:所有|全部)(?:学生|同学)的?(?:学号|学生编号){_GROUP_END}")
_GROUP_QUESTION = re.compile(
    rf"{_GROUP_PREFIX}(?:了解|看看)?(?:一下)?(?:{_MY_GROUP}|所带(?:学生|同学))的?"
    r"(?P<field>资料|情况|信息|姓名和班级还是学号|名单还是学号)(?:呢|吗)?[。？！?!]?"
)


def roster_question(text: str) -> Literal["confirmation", "single_choice"] | None:
    """Only propose a read. An unspecified field never authorizes a full directory."""
    match = _GROUP_QUESTION.fullmatch(re.sub(r"\s+", "", without_greeting(text)))
    if match:
        return "confirmation" if match["field"] == "资料" else "single_choice"
    return None


@dataclass(frozen=True)
class GroupRead:
    view: GroupView
    previous: bool
    requires_roster: bool = False


def group_read(text: str) -> GroupRead | None:
    """Only a complete directory request may inherit a group. No export or extra instructions."""
    value = re.sub(r"\s+", "", without_greeting(text))
    if _ROSTER_IDS.fullmatch(value):
        return GroupRead("student_id", previous=True, requires_roster=True)
    match = _GROUP_READ.fullmatch(value)
    return GroupRead(match.lastgroup, bool(match["previous"])) if match else None


_PROFILE_READ = re.compile(
    rf"(?:(?:他|她|该生|这位学生|这位同学|这个学生|该同学|该学生|(?:学生)?(?P<name>{NAME})(?:同学)?)的?)?"
    r"(?:(?:原始|完整|详细|原版|最新)的?)?"
    rf"(?:(?P<fields>{_FIELD_QUERY})|(?P<profile>{_PROFILE_QUERY})"
    rf"|{_DIRECTORY_FIELD})"
    r"(?:发给我|(?:能否|能|可以)?给我(?:看看|看一下|看)?|是多少|是什么|多少|展示一下|发我|告诉我)?"
    r"(?:呢|吧|吗)?(?:[，,]?谢谢)?[。？！?!]?"
)


# The reviewer and the managed directory share the same complete single-student grammar.
NUMBER_READ = re.compile(
    r"(?:请)?(?:帮我)?(?:查询|查看|查一下|查)?\s*(?:学号(?:为|是|[:：])?)?\s*"
    r"([0-9]{10})\s*(?:同学)?(?:的)?(个人信息|基本信息|学生信息|画像|邮箱|电话|联系方式)?[。？?]?"
)


def profile_read(text: str) -> ProfileRead | None:
    """Match the entire single-student request for both review and dispatch."""
    value = re.sub(r"\s+", "", without_greeting(text))
    match = _PROFILE_READ.fullmatch(value, _PROFILE_PREFIX.match(value).end())
    if not match:
        return None
    name = match["name"]
    if name and (not _valid_name(name) or _RESTRICTED.search(name) or name in {"全系", "全年级", "全院"}):
        return None
    return ProfileRead(name, None if match["fields"] else match.lastgroup)


def named_read(text: str) -> NamedRead | None:
    # Consume the request verb once. Backtracking would turn 查询他 or 查上 into a name.
    prefix = _READ_PREFIX.match(text)
    match = _NAMED.fullmatch(text, prefix.end())
    if not match or _RESTRICTED.search(text):
        return None
    names = tuple(s for s in match.group("first", "second") if s)
    if len(set(names)) != len(names) or not all(map(_valid_name, names)):
        return None
    masked = text
    for key, label in (("second", "学生乙"), ("first", "学生甲")):
        if match[key]:
            start, end = match.span(key)
            masked = masked[:start] + label + masked[end:]
    return NamedRead(names, match["fields"], masked, bool(re.search(_NAMESAKE, text[:match.start("first")])))


# One named student followed by a pronoun. No free text or system calls. This form
# is used only to mask the name for review, not to infer permissions or select tools.
_PAIRED_READ = re.compile(
    rf"(?:请)?(?:帮我)?(?:查一下|看看|查查|查询|看一下)(?P<name>{NAME})(?:同学)?"
    r"(?:的|有哪些|适合哪些|有什么)(?:校招机会|实习机会|招聘岗位|实习岗位|就业方向|求职方向)"
    r"[，,。；;？?]?(?:也|再|并|同时|顺便)(?:查一下|看看|查查|查询|看一下|查)"
    r"(?:他|她|该生|这位同学)的?(?:本学期|这学期|上学期)?的?(?:成绩|学业情况|绩点|学分|均分)[。？?]?"
)


def masked_read(text: str) -> str | None:
    if read := named_read(text):
        # General advising questions keep the established review of the full original wording.
        if (len(read.names) == 1 and not read.distinguish
                and re.fullmatch(r"成绩|学业(?:表现|情况)|就业建议|求职方向|就业方向|招聘岗位", read.fields)):
            return None
        return read.masked_text
    match = _PAIRED_READ.fullmatch(text)
    if not match or _RESTRICTED.search(text) or not _valid_name(match["name"]):
        return None
    start, end = match.span("name")
    return text[:start] + "学生甲" + text[end:]


_NOTICE = re.compile(
    r"(?:我想|请问|请|麻烦)?(?:帮我|帮忙)?"
    r"(?:查一下|查询|查|找一找|找一下|找|核对|看看|搜一下|搜索|检索|有没有|有无)?"
    r"(?:学校|校内|校方)(?:有没有|是否|有无|有(?!关))?(?:发过|发布的|发布过|下发的|下发过)?(?:关于|有关|组织)?"
    r"(?P<topic>[\u4e00-\u9fffA-Za-z0-9]{2,36}?)(?:的)?(?:校内|正式|相关)?"
    r"(?:安排|通知|公告|文件)(?:的)?(?:原文|发布日期|发布时间|报名时间)?"
    r"(?:吗|有哪些|在哪(?:里|儿)?(?:可以|能)?(?:查到|看到|查看|查|看)?|发布了?吗|有吗|是什么时候)?[？?。]?"
)
_NOTICE_INVERSE = re.compile(
    r"(?:哪份|哪个|什么)(?:校内|学校|校方)(?:文件|通知|公告)(?:写了|提到|包含|规定了)"
    r"(?P<topic>[\u4e00-\u9fffA-Za-z0-9]{2,36}?)(?:的)?(?:报名时间|安排|发布日期|要求|时间)[？?。]?"
)


def notice_topic(text: str) -> str | None:
    match = _NOTICE.fullmatch(text) or _NOTICE_INVERSE.fullmatch(text)
    if not match or _RESTRICTED.search(match["topic"]) or re.search("录取|录用|面试|求职|招聘|成绩|补考|学分|学生资料|发给|转给|帮我写|不要|不想", text):
        return None
    return match["topic"]


# The reviewer and the router must agree on the same bounded, whole-message read.
ScreenFocus = Literal["priority", "graduation", "decline", "streak", "academic"]

_WHO = r"(?:哪些(?:学生|同学|人)|谁|有谁)"
_SCOPE = r"(?:我(?:所)?(?:带|负责|管理|管辖|分管)(?:的)?|我班的?|我的)"
_SCREEN_PREFIX = (
    r"(?:请)?(?:帮我|给我)?(?:批量筛查一下|筛查一下|筛查|看看|查一下|查询|列出|找出|查查|查)?"
    rf"(?:{_SCOPE}(?:学生|同学)?(?:中|里|当中)?[，,]?)?"
    r"(?:目前|现在|本学期|这学期)?(?:有)?"
)
_DECLINE = r"(?:连续(?:两|2)(?:个)?学期(?:的)?(?:成绩|均分|平均分)?(?:都)?(?:下降|下滑|回落)|(?:成绩|均分|平均分)连续(?:两|2)(?:个)?学期(?:下降|下滑|回落)|(?:成绩|均分|平均分)连续(?:下降|下滑|回落))"
_SCREEN_PATTERNS: dict[ScreenFocus, str] = {
    "priority": rf"{_WHO}(?:最)?(?:需要|值得|应该)(?:我)?(?:优先|重点|先)关注|(?:需要|值得)(?:我)?(?:优先|重点)关注的(?:学生|同学)(?:有谁|有哪些)?",
    "graduation": rf"{_WHO}(?:可能会?|有|存在|面临)?(?:延毕|延期毕业|延迟毕业)(?:的?风险)?|(?:有|存在)?延毕风险的(?:学生|同学)(?:有哪些|有谁)?",
    "decline": rf"{_WHO}(?:最近|近)?{_DECLINE}|{_DECLINE}的(?:学生|同学)(?:有哪些|有谁)?",
    "streak": rf"{_WHO}(?:最近)?连续(?:(?:两|2)个?学期)?(?:有)?(?:挂科|不及格|课程未通过)|连续挂科的(?:学生|同学)(?:有哪些|有谁)?",
    "academic": rf"{_WHO}(?:有|存在|面临)学业风险|(?:批量)?筛查(?:我(?:所)?带的?学生的?)?学业风险|(?:学生)?学业风险(?:批量)?筛查",
}


def screening_request(message: str) -> tuple[ScreenFocus, int] | None:
    text = re.sub(r"\s+", "", message)
    page = re.search(r"[，,]?第([1-9]\d?)页[。？?]?$", text)
    if page:
        text = text[:page.start()]
    for focus, pattern in _SCREEN_PATTERNS.items():
        if re.fullmatch(_SCREEN_PREFIX + "(?:" + pattern + r")(?:[？?，,。]?(?:为什么|请说明原因|原因是什么))?[？?。]?", text):
            return focus, int(page[1]) if page else 1
    return None


def scoped_screening_message(message: str) -> str | None:
    """State the service's roster limit only to the reviewer. Keep the entire original question."""
    if screening_request(message) is None:
        return None
    if re.search(_SCOPE, re.sub(r"\s+", "", message)):
        return message
    return "我带的学生中，" + message
