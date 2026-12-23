"""Check outstanding mandatory courses against a dated graduation review window."""

import json
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StrictBool, model_validator

from .assessment import Assessment, strongest


class Course(BaseModel):
    model_config = ConfigDict(extra="forbid")

    course_id: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=80)
    credits: FiniteFloat = Field(gt=0, strict=True)
    status: Literal["failed", "uncompleted"]
    offered: StrictBool | None = None
    registration_opens: date | None = None
    registration_closes: date | None = None
    registered: StrictBool | None = None
    exam_on: date | None = None
    recognition_on: date | None = None

    def check(self, as_of: date, audit: date | None) -> Assessment:
        action = "重修" if self.status == "failed" else "补修"
        title = f"《{self.name}》{self.credits:g} 学分，{'未通过' if self.status == 'failed' else '未完成'}"
        start, end = self.registration_opens, self.registration_closes
        exam, recognition = self.exam_on, self.recognition_on
        dates = [d for d in (start, end, exam, recognition) if d]
        if (dates != sorted(dates) or (self.registered and start and start > as_of)
                or (self.offered is False and (self.registered or dates))):
            return Assessment("medium", f"{title}。排期与报名资料有冲突，请先核实。", False)
        if audit and audit < as_of:
            return Assessment("unknown", f"{title}。审核日已过，请核实实际认定结果。", False)
        if self.offered is False:
            return Assessment("high", f"{title}。本轮未开课，请核对其他{action}机会。", True)

        parts = [title]
        blocked = False
        missing = []
        if self.offered is None:
            missing.append("开课状态")
        if self.registered is True:
            parts.append(f"已报名{action}")
        elif self.registered is None:
            missing.append("报名状态")
        elif end and as_of > end:
            blocked = True
            parts.append(f"未报名，已错过 {end} 截止日，请核实补报机会")
        elif start and start > as_of:
            parts.append(f"{start} 开始报名")
        elif start and end:
            parts.append(f"截至快照日尚未报名，报名截止日 {end}")
        else:
            parts.append("尚未报名")
            missing.append("报名窗口")
        if exam:
            parts.append(f"考核日 {exam}")
        else:
            missing.append("考核日")
        if recognition:
            parts.append(f"预计 {recognition} 认定成绩")
        else:
            missing.append("成绩认定日")
        if not audit:
            missing.append("毕业审核日")
        elif (recognition and recognition > audit) or (exam and exam > audit) or (start and start > audit):
            blocked = True
            late = f"成绩认定比审核晚 {(recognition - audit).days} 天，" if recognition else ""
            parts.append(f"{late}按此排期赶不上审核，请核实能否提前认定或另行补修")
        elif recognition and recognition <= as_of:
            missing.append("实际成绩及认定结果")
        elif not blocked and not missing:
            condition = "通过后" if self.registered else "按时报名并通过后"
            parts.append(f"{condition}有望赶上审核")
        if missing:
            parts.append("待核实" + "、".join(missing))
        return Assessment("high" if blocked else "medium", "，".join(parts) + "。", not missing)


class Requirements(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: str
    as_of: date
    required_earned: FiniteFloat | None = Field(default=None, ge=0, strict=True)
    audit_on: date | None = None
    outstanding: list[Course] | None = None

    @model_validator(mode="after")
    def unique_courses(self):
        courses = self.outstanding or []
        if len({item.course_id for item in courses}) != len(courses):
            raise ValueError("必修课重复")
        return self

    def assess(self, minimum: int, total_gap: int, *, show_dates: bool) -> Assessment:
        lines = []
        levels = []
        complete = True
        if self.required_earned is None:
            lines.append(f"必修学分要求 {minimum}，已获必修学分待核实。")
            complete = False
        else:
            gap = max(0, minimum - self.required_earned)
            difference = f"尚差 {gap:g} 学分" if gap else "已达到必修学分门槛"
            lines.append(f"必修学分 {self.required_earned:g}/{minimum}，{difference}。")
            if gap:
                levels.append("medium")
                if total_gap:
                    lines.append("必修学分计入总学分，两项缺口不相加。")
        if self.outstanding is None:
            lines.append("缺少必修课完成明细，请核对未通过和未修课程。")
            complete = False
        elif not self.outstanding:
            lines.append("该批明细未列出待补修的必修课。")
        elif show_dates:
            if self.audit_on:
                lines.append(f"模拟毕业审核日 {self.audit_on}，以下排期按 {self.as_of} 的记录核对。")
            for course in self.outstanding:
                check = course.check(self.as_of, self.audit_on)
                levels.append(check.level)
                lines.append(check.text)
                complete &= check.complete
        else:
            levels.append("medium")
            lines.append("待完成的必修课有" + "、".join(f"《{c.name}》{c.credits:g} 学分" for c in self.outstanding) + "。")
        return Assessment(strongest(*levels, complete=False), "\n".join(lines), complete)


def read_requirements(path: Path, student_id: str, plan: str, as_of: date, earned: int) -> Requirements | None:
    """A missing or conflicting supplement cannot invalidate independently verified totals."""
    try:
        catalog = json.loads(path.read_text(encoding="utf-8"))
        if catalog["data_source"] != "mock" or student_id not in catalog["students"]:
            return None
        details = Requirements.model_validate(catalog["students"][student_id])
    except (OSError, KeyError, TypeError, ValueError):
        return None
    if (details.plan != plan or details.as_of != as_of
            or details.required_earned is not None and details.required_earned > earned):
        return None
    return details
