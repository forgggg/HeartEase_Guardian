"""Clause-local evidence. A domain hit alone never establishes a projection."""
import re
from dataclasses import dataclass

from .models import AcademicMetric, OutputField
from .registry import METRICS

# Strong terms are independently meaningful. Weaker terms only corroborate a
# model proposal. Never treat a required or outstanding credit as one earned.
_TERMS = {
    "绩点": r"绩点|(?<![a-z])gpa(?![a-z])",
    "平均分": r"平均分|均分|平均成绩|成绩均值|成绩平均|分数平均",
    "已获学分": r"(?:已[经]?|累计|一共)?(?:获[得]?|修[完得过到]?|取得|拿到|赚到|攒下|积累)(?:了|的|多少|几个?|共|到手){0,4}学分|已得学分",
    "缺勤次数": r"(?:缺勤|缺课|旷课|未到课|没到课)(?:的|有|了|过|共)?(?:几|多少|次|回|记录|情况|总数|计数)|考勤.{0,3}缺(?:了|过)?(?:几|多少|次)|(?:几|多少)(?:次|回)(?:没到课|缺勤|缺课)",
}
_HINTS = {
    "平均分": r"平均|均值|均数|(?:各科|各门|几门|每科|门课).{0,10}(?:平摊|摊|折合|平均|每科|每门)",
    "绩点": r"学点|绩分",
    "已获学分": r"学分|修了.{0,5}分",
    "缺勤次数": r"缺勤|(?:缺|旷).{0,6}课|旷课|逃课|翘课|没.{0,5}(?:来|上|到|去).{0,3}课|缺席|未到|考勤.{0,6}缺",
}
_GPA = re.compile(r"(?:平均)?(?:学分)?绩点|(?<![a-z])gpa(?![a-z])", re.IGNORECASE)
_CREDIT_CONTEXT = re.compile(r"应修|应获|未修|没修|没拿|差|欠|毕业|要求|必修|选修|修够|还需|修满(?!的)|修读计划|学分缺口")
_OTHER_READ = re.compile(
    r"学分修得(?:怎么样|如何|怎样)|挂科|补考|重修|及格|通过|出勤率|缺勤率|到课率|趋势|排名|分布|哪[些门天]|"
    r"(?:成绩|学业|考勤|学分)(?:情况|概况|明细|记录|详情|怎么样|如何)|"
    r"(?:学业|成绩|考勤|学分)(?:和|与|及|、)|(?:和|与|及|、)(?:课程|成绩|学业|考勤|学分)"
)
_EXCLUDED = re.compile(r"不含|不要|不看|(?<!分)别查|不查|排除|除去|剔除|去掉|不算|不计|不包括|只算|仅算|只统计|只计|仅统计|(?:仅|只)(?:看|查|算|要)?(?:必修|选修|公共|专业|[一二三四五六七八九十]门)|"
                       r"(?:必修|选修|公共|专业)(?:课程?|科目)的?(?:平均|均分|绩点)|(?:排名|排第|最高分|最低分)")
# A relative period can be canonicalized. Other windows must not become "latest".
_UNSUPPORTED_WINDOW = re.compile(
    r"(?:上上|下下|前[一二两三四五六七八九十\d]+|最近?[一二两三四五六七八九十\d]+)(?:个)?(?:学期|月|周|天)|"
    r"(?:上|这|本|下)(?:个)?月|(?:去年|今年|前年|20\d\d年?|大[一二三四五])(?:的|[上下]半?学期)?"
)


@dataclass(frozen=True)
class Projection:
    metric: AcademicMetric | None
    possible: frozenset[OutputField]
    restricted: bool = False

    @property
    def unresolved(self) -> bool:
        return self.restricted or bool(self.possible and not self.metric)


def projection(text: str) -> Projection:
    """One field may have several clues. A compound term belongs to just one field."""
    value = _GPA.sub("绩点", text)
    definite = {m for m, term in _TERMS.items() if re.search(term, value, re.IGNORECASE)}
    possible = definite | {m for m, term in _HINTS.items() if re.search(term, value)}
    if _CREDIT_CONTEXT.search(value):
        definite.discard("已获学分")
        possible.discard("已获学分")
    restricted = bool(_EXCLUDED.search(text) or _UNSUPPORTED_WINDOW.search(text))
    if not possible:
        return Projection(None, frozenset(), restricted)
    if _OTHER_READ.search(value) or re.search("要求|规定|毕业|差多少|还缺", value):
        # Preserve an explicit overview or a composite academic analysis.
        return Projection(None, frozenset(), restricted)
    if possible == {"已获学分"} and not re.search("获|已|拿|攒|修|多少|几个|积|挣|赚|有|到账|到手", value):
        return Projection(None, frozenset(), restricted)
    if possible == {"缺勤次数"} and not re.search(r"几|多少|次|回|数|记录|情况|频率|统计|缺勤[吗呢]?$", value):
        return Projection(None, frozenset(), restricted)
    field = next(iter(definite)) if len(possible) == len(definite) == 1 and not restricted else None
    return Projection(field, frozenset(METRICS[m] for m in possible), restricted)


def canonical_period(period: str) -> str:
    if re.fullmatch(r"[上这下](?:个|一)?学期", period):
        return ("本" if period[0] == "这" else period[0]) + "学期"
    return period
