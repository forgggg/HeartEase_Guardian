"""Evidence-based, advisory grading, independent of the recorded warning level."""

from dataclasses import dataclass

from pydantic import BaseModel, Field, FiniteFloat

from ..xh.app.domain.fenghuo_policy import DROP_POINTS

LEVELS = {"low": "低", "medium": "中", "high": "高", "critical": "严重"}


def strongest(*levels: str, complete: bool) -> str:
    """Missing evidence never suppresses a known hit or creates a low-risk result."""
    return next((level for level in reversed(LEVELS) if level in levels), "low" if complete else "unknown")


def rating(level: str) -> str:
    return LEVELS[level] + "风险" if level in LEVELS else "待核实"


@dataclass(frozen=True)
class Assessment:
    level: str
    text: str
    complete: bool
    articles: tuple[str, ...] = ()


def combine(term: Assessment, graduation: Assessment, *, same_date: bool) -> Assessment:
    """Cross-snapshot evidence stays visible but cannot support one present-day grade."""
    complete = same_date and term.complete and graduation.complete
    level = "unknown"
    if not same_date:
        heading = "资料截止日不同或缺失，暂不合并定级。请先核对最新毕业进度。"
    elif not complete or "unknown" in {term.level, graduation.level}:
        heading = "综合等级待核实，以下是两项可查到的依据。"
    else:
        level = strongest(term.level, graduation.level, complete=True)
        heading = f"综合研判 · {rating(level)}，取学期与延毕研判中较高的等级。"
    heading += "仅凭均分变化无法确定能否按期毕业。"
    return Assessment(level, "\n\n".join((heading, term.text, graduation.text)), complete and level != "unknown",
                      (*term.articles, *graduation.articles, "combined"))


class Term(BaseModel):
    term: str = Field(pattern=r"^\d{4}-(?:spring|autumn|1|2)$")
    average: FiniteFloat | None = Field(ge=0, le=100)
    failed: int = Field(ge=0, strict=True)
    unknown: int = Field(ge=0, strict=True)
    required_failed: list[str] = Field(default_factory=list)

    @property
    def number(self) -> int:
        year, season = self.term.split("-")
        return int(year) * 2 + int(season in {"2", "autumn"})


def grade_trend(terms: list[Term]) -> Assessment:
    if not terms or terms[0].average is None:
        return Assessment("unknown", "缺少所查学期的完整成绩，无法比较均分。", False)
    current = terms[0].average
    if len(terms) < 2 or terms[1].average is None:
        return Assessment("unknown", f"本期均分 {current:g}，缺少相邻上学期的完整成绩，无法判断升降。", False)
    previous = terms[1].average
    change = round(current - previous, 2)
    direction = f"下降 {abs(change):g} 分" if change < 0 else f"上升 {change:g} 分" if change else "持平"
    series = terms[:3] if len(terms) == 3 and terms[2].average is not None else terms[:2]
    evidence = " → ".join(f"{item.term} 学期 {item.average:g}" for item in reversed(series))
    text = f"课程均分 · {evidence}，本期{direction}。"
    dropping = len(series) == 3 and series[2].average > previous > current
    if dropping:
        text += "连续两次下降，建议核对分数回落较大的课程。"
    elif change <= -DROP_POINTS:
        text += f"已达到单次下降 {DROP_POINTS} 分的关注线，建议核对课程难度和学习情况。"
    elif len(series) == 2 and change < 0:
        text += "只有一次可比较的回落，尚不能认定为连续下降。"
    return Assessment("medium" if dropping or change <= -DROP_POINTS else "none", text, True)


def failure_streak(terms: list[Term]) -> Assessment:
    if not terms:
        return Assessment("unknown", "缺少课程通过记录，无法核实连续挂科情况。", False)
    current = terms[0]
    length = 0
    for term in terms:
        if not term.failed:
            break
        length += 1
    lines = []
    if current.required_failed:
        lines.append("本期未通过的必修课有" + "、".join(current.required_failed) + "，请核实补考或重修安排。")
    if length >= 2:
        counts = "、".join(f"{t.term} 学期{'至少' if t.unknown else ''} {t.failed} 门"
                          for t in reversed(terms[:length]))
        lines.append(f"连续 {length} 个学期有课程未通过（{counts}），建议逐门核对补修情况。")
    elif current.failed:
        lines.append(f"本期{'至少' if current.unknown else ''}有 {current.failed} 门课程未通过。")
        if len(terms) < 2 or terms[1].unknown:
            lines.append("上学期记录不足，无法判断是否连续挂科。")
        else:
            lines.append("上学期未发现挂科。")
    elif not current.unknown:
        lines.append("本期课程均已通过，未见连续挂科。")
    if current.unknown:
        lines.append(f"另有 {current.unknown} 门课程的通过状态待核实。")
    level = "high" if length >= 2 or current.required_failed else "medium" if current.failed else "none"
    complete = not current.unknown and (length != 1 or len(terms) >= 2 and not terms[1].unknown)
    return Assessment(level, "".join(lines), complete)
