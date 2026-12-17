"""Recognize bounded read requests without consulting identity, history or data services."""
import re
from dataclasses import dataclass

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


def _valid_name(name: str) -> bool:
    # Ambiguous verb/negation boundaries must stay visible to the normal reviewer.
    return not name.endswith(("同学", "的", "不", "别", "和", "与", "查", "看", "只", "要",
                              "先", "再", "还", "也", "有", "没", "想", "无", "请", "给")) and name not in {
        *CAREER_FRAGMENTS, "同学", "姓名", "学生", "全国", "个人", "其他人", "查询", "能否", "能不能", "全体",
        "班上", "全班", "这位", "两个", "成绩", "就业", "明天", "今年", "本学期", "上学期", "下学期",
    }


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
