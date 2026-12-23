"""Read-only roster screening. Do not promote a historical snapshot to a current warning."""

from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from ..campus_queries import student_label
from ..intent.screening import ScreenFocus
from ..wendian.plans import Plan
from ..xh.app.domain.fenghuo_policy import VERSION, Clause, risk_policy
from .assessment import LEVELS, failure_streak, grade_trend, rating
from .program import assess_program, load_program
from .signals import Snapshot, assess_term

ScreenPurpose = Literal["combined", "risk", "program"]
PRIORITY = ("critical", "high", "medium", "review")
PAGE_SIZE = 15
TITLES = {
    "priority": "优先关注", "academic": "学期学业风险", "graduation": "延毕风险",
    "decline": "连续两个学期均分下降", "streak": "连续挂科",
}


def purpose_for(focus: ScreenFocus) -> ScreenPurpose:
    if focus == "priority":
        return "combined"
    return "program" if focus == "graduation" else "risk"


class Row(BaseModel):
    student_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    name: str = ""
    data: Snapshot | None


class Roster(BaseModel):
    purpose: ScreenPurpose
    rows: list[Row] = Field(max_length=500)

    @model_validator(mode="after")
    def validate_scope(self):
        if len(self.rows) != len({r.student_id for r in self.rows}):
            raise ValueError("批次学生重复")
        for r in self.rows:
            if r.data and (r.data.student_id != r.student_id or r.data.purpose != self.purpose):
                raise ValueError("学生或用途不一致")
        if (len({r.data.term for r in self.rows if r.data and r.data.term}) > 1
                or len({r.data.signal.version for r in self.rows if r.data and r.data.signal}) > 1):
            raise ValueError("批次学期或规则版本不一致")
        return self


@dataclass(frozen=True)
class Finding:
    ref: str
    label: str
    level: str
    evidence: str
    action: str
    period: str
    articles: tuple[str, ...] = ()
    plan: Plan | None = None

    @property
    def category(self) -> str:
        return "进度待更新" if self.level == "review" else rating(self.level)


@dataclass(frozen=True)
class Report:
    refs: list[str]
    findings: list[Finding]
    incomplete: int
    focus: ScreenFocus

    def page_items(self, page: int) -> list[Finding]:
        start = (page - 1) * PAGE_SIZE
        return self.findings[start:start + PAGE_SIZE]

    def summary(self, *, page: int = 1) -> tuple[str, list[str]]:
        # Human-readable labels are bound locally after moderation, outside model context.
        lines = [f"烽火联调 · {TITLES[self.focus]}",
                 f"授权范围内共 {len(self.refs)} 人，符合筛查条件的有 {len(self.findings)} 人。"]
        if self.incomplete:
            reason = {"decline": "需三个相邻学期的完整均分", "graduation": "需核对培养方案和累计修读进度",
                      "streak": "需核对相邻学期的课程通过情况"}.get(self.focus, "需补齐或更新资料")
            lines.append(f"{self.incomplete} 人资料不全或日期不一致，{reason}。已核实的信号仍列出。")
        if not self.findings:
            if self.refs:
                lines.append("在可核实的资料中暂未发现符合条件的记录。" if self.incomplete < len(self.refs)
                             else "现有资料不足以判断，不能据此排除风险。")
            else:
                lines.append("当前没有可筛查的学生。")
        labels = []
        pages = (len(self.findings) + PAGE_SIZE - 1) // PAGE_SIZE
        if pages and page > pages:
            lines.append(f"本次结果共 {pages} 页，没有第 {page} 页。")
        elif pages > 1:
            lines.append(f"第 {page} 页，共 {pages} 页。")
        for i, item in enumerate(self.page_items(page), 1):
            lines.append(f"\n学生{i} · {item.category}\n{item.evidence}\n建议{item.action}。")
            labels.append(item.label)
        if page < pages:
            lines.append(f"在原问题末尾加上「第{page + 1}页」可继续查看。翻页时按最新授权和资料重新筛查。")
        lines.append("\n仅供辅导员核实，未新增正式预警。")
        return "\n".join(lines), labels


def _term_signal(data: Snapshot, focus: ScreenFocus, policy: dict[str, Clause]) -> tuple[str, str, bool, tuple[str, ...]]:
    terms = data.terms
    if focus == "decline":
        if len(terms) != 3 or any(t.average is None for t in terms):
            return "", "", False, ()
        if terms[2].average > terms[1].average > terms[0].average:
            return "medium", grade_trend(terms).text, True, ("trend",)
        return "", "", True, ()
    if focus == "streak":
        if len(terms) >= 2 and all(t.failed for t in terms[:2]):
            return "high", failure_streak(terms).text, True, ("streak",)
        known_break = any(not t.failed and not t.unknown for t in terms[:2])
        return "", "", known_break, ()

    result = assess_term(data, policy=policy)
    if result.level not in {"medium", "high", "critical"}:
        return "", "", result.complete, ()
    evidence = []
    keys = ["grade"]
    if data.signal and data.signal.level in LEVELS and data.signal.sources() is not None:
        keys.extend(data.signal.sources())
        evidence.append(data.signal.details(history=True))
    if terms and terms[0].failed:
        keys.append("streak" if len(terms) > 1 and terms[1].failed else "single")
        if terms[0].required_failed:
            keys.append("required")
        evidence.append(failure_streak(terms).text)
    trend = grade_trend(terms)
    if trend.level == "medium":
        keys.append("trend")
        evidence.append(trend.text.split("，建议")[0].rstrip("。") + "。")
    return result.level, f"{data.term} 学期，" + "".join(evidence), result.complete, tuple(keys)


def _graduation_signal(data: Snapshot, policy: dict[str, Clause]) -> tuple[str, str, bool, tuple[str, ...], Plan | None]:
    program = load_program(data, need_progress=True)
    plan, progress, details = program.plan, program.progress, program.requirements
    if not plan or not progress or program.conflict:
        return "", "", False, (), None
    result = assess_program(program, include_policy=False, policy=policy)
    if result.level not in {"medium", "high"}:
        return "", "", result.complete and result.level != "unknown", (), None
    reasons = []
    if progress.earned < plan.minimum:
        reasons.append(f"总学分尚差 {plan.minimum - progress.earned} 学分")
    if details:
        if details.required_earned is not None and details.required_earned < plan.required:
            reasons.append(f"必修尚差 {plan.required - details.required_earned:g} 学分")
        for course in details.outstanding or []:
            check = course.check(progress.as_of, details.audit_on)
            if check.level == "high":
                if course.recognition_on and details.audit_on and course.recognition_on > details.audit_on:
                    days = (course.recognition_on - details.audit_on).days
                    reasons.append(f"《{course.name}》预计认定日比审核晚 {days} 天")
                else:
                    reasons.append(check.text.split("，请核")[0].split("。请核")[0].rstrip("。"))
                break
        if not reasons and details.outstanding:
            reasons.append("仍有必修课待完成")
    if not reasons:
        return "", "", False, (), None
    # Crossing a deadline calls for an update, never a prediction about the current student.
    stale = (data.purpose == "combined" and (data.as_of or "").split("T")[0] != progress.as_of.isoformat()
             or details and details.audit_on and details.audit_on < date.today())
    level = "review" if stale else result.level
    label = "的历史记录" if stale else "的毕业进度"
    return level, f"按 {progress.as_of} {label}，" + "，".join(reasons) + "。", (
        result.complete and not stale
    ), result.articles + (("combined",) if stale else ()), plan


def screen(roster: Roster, focus: ScreenFocus) -> Report:
    if roster.purpose != purpose_for(focus):
        raise ValueError("用途不一致")
    policy = risk_policy()
    if not policy:
        raise ValueError("筛查依据暂不可核实")
    findings = []
    incomplete = 0
    refs = ["xh:" + row.student_id for row in roster.rows]
    for row, ref in zip(roster.rows, refs, strict=True):
        data = row.data
        if data is None or data.source_kind == "mysql":
            incomplete += 1
            continue
        level, evidence, complete = "", "", True
        articles, plan = (), None
        if roster.purpose != "program":
            level, evidence, complete, articles = _term_signal(data, focus, policy)
        action = "核对成绩、考勤及补修情况"
        if "均分" in evidence and "未通过" not in evidence:
            action = "核对分数回落较大的课程，了解学习困难"
        if roster.purpose != "risk":
            try:
                grad, detail, valid, extra, plan = _graduation_signal(data, policy)
            except (OSError, TypeError, KeyError, ValueError):
                grad, detail, valid = "", "", False
            complete &= valid
            if grad:
                if not level or PRIORITY.index(grad) < PRIORITY.index(level):
                    level = grad
                    action = "更新补修和毕业审核结果" if grad == "review" else "核对学分缺口与成绩认定时间"
                evidence += detail
                articles += extra
            elif not valid and level:
                evidence += "毕业进度资料不全。"
        incomplete += int(not complete)
        if level:
            name = student_label(row.name, data.class_name)
            if articles:
                evidence += "依据 " + VERSION + " " + "、".join(policy[k].locator.split()[0] for k in articles) + "。"
            if plan:
                evidence += f"培养方案 {plan.version} 第二、三条。"
            findings.append(Finding(ref, name, level, evidence, action, data.term or "", articles, plan))
    findings.sort(key=lambda item: (PRIORITY.index(item.level), item.label, item.ref))
    return Report(refs, findings, incomplete, focus)
