"""Interpret authorized warning snapshots without re-evaluating historical rules."""

import operator
import re
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from ..xh.app.domain.fenghuo_policy import ARTICLES, DEMO_RULES, DEMO_VERSION, Clause, risk_policy
from .assessment import LEVELS, Assessment, Term, failure_streak, grade_trend, rating, strongest

METRICS = {
    "failed_course_count": "未通过课程数", "core_failed_course_count": "未通过核心课程数",
    "absence_count": "缺勤次数", "late_count": "迟到次数", "average_score": "平均分",
    "previous_average_score": "上学期平均分", "average_score_change": "平均分变化",
    "earned_credits": "学期已获学分", "expected_credits": "学期应获学分",
    "credit_gap": "学期学分缺口", "credit_completion_rate": "学期学分完成率",
    "remedial_course_count": "补考课程数", "retake_course_count": "重修课程数",
    "gpa": "绩点", "cet4_score": "四级成绩", "cet6_score": "六级成绩",
}
REVIEWS = {None: "待复核", "confirmed": "复核确认", "rejected": "复核驳回，不计为有效预警"}
Purpose = Literal["history", "risk", "program", "combined"]


class Condition(BaseModel):
    field: str
    rule_id: str | None = Field(default=None, pattern=r"^FH_(?:DEMO|DOC)_\d{3}$")
    rule_level: Literal["low", "medium", "high", "critical"] | None = None
    locator: str | None = Field(default=None, max_length=48)
    operator: Literal[">=", ">", "<", "<=", "=="]
    threshold: FiniteFloat
    actual_value: FiniteFloat | None
    is_lower_bound: bool = Field(default=False, strict=True)
    status: Literal["hit", "miss", "insufficient_data"]

    def describe(self) -> str:
        label = METRICS.get(self.field, "学业指标")
        if self.status == "insufficient_data" or self.actual_value is None:
            return f"{label}待核实"
        symbol = {">=": "≥", "<=": "≤", "==": "="}.get(self.operator, self.operator)
        location = ""
        if self.locator in {v[0] for v in ARTICLES.values()} or re.fullmatch(r"第 [0-9]+ [段页]", self.locator or ""):
            location = f"〔{self.locator}〕"
        qualifier = "至少 " if self.is_lower_bound else ""
        return f"{label} {qualifier}{self.actual_value:g}（触发条件 {symbol} {self.threshold:g}）{location}"


class Signal(BaseModel):
    version: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.-]+$")
    level: Literal["low", "medium", "high", "critical", "none", "unknown"]
    conditions: list[Condition]

    @model_validator(mode="after")
    def consistent(self):
        if any(c.status == "hit" for c in self.conditions) != (self.level in LEVELS):
            raise ValueError("预警级别与条件不一致")
        if any(c.status != "insufficient_data" and c.actual_value is None for c in self.conditions):
            raise ValueError("判定缺少实际值")
        compare = {">=": operator.ge, ">": operator.gt, "<=": operator.le, "<": operator.lt, "==": operator.eq}
        for c in self.conditions:
            if c.is_lower_bound and (
                c.field != "failed_course_count" or c.operator not in {">=", ">"} or c.status != "hit"
                or c.actual_value < 1 or not c.actual_value.is_integer()
            ):
                raise ValueError("未通过门数下限只能证明已命中递增阈值")
            if c.status != "insufficient_data" and compare[c.operator](c.actual_value, c.threshold) != (c.status == "hit"):
                raise ValueError("触发判断与实际值不符")
        return self

    def sources(self) -> tuple[str, ...] | None:
        """Current rules need an approved demo clause or an immutable publication locator."""
        keys = []
        hits = []
        for c in self.conditions:
            if self.version == DEMO_VERSION:
                if c.field not in DEMO_RULES:
                    return None
                key, threshold, rule_id = DEMO_RULES[c.field]
                if (c.threshold != threshold or c.operator != ">=" or c.rule_id not in (None, rule_id)
                        or c.rule_level not in (None, "high") or c.locator not in (None, ARTICLES[key][0])):
                    return None
                keys.append(key)
                level = "high"
            elif (re.fullmatch(r"document-[0-9a-f]{32}", self.version)
                  and re.fullmatch(r"FH_DOC_\d{3}", c.rule_id or "")
                  and re.fullmatch(r"第 [0-9]+ [段页]", c.locator or "") and c.rule_level):
                level = c.rule_level
            else:
                return None
            if c.status == "hit":
                hits.append(level)
        if hits and strongest(*hits, complete=False) != self.level:
            return None
        return tuple(keys)

    def details(self, *, history: bool = False) -> str:
        parts = [c.describe() for c in self.conditions if not history or c.status == "hit"]
        return "，".join(parts) + f"。规则版本 {self.version}。"


class Record(BaseModel):
    created_at: datetime
    review: Literal["confirmed", "rejected"] | None
    signal: Signal


class Snapshot(BaseModel):
    student_id: str
    class_name: str
    source_kind: Literal["mock", "excel", "mysql"]
    purpose: Purpose
    term: str | None = None
    as_of: str | None = None
    major: str = ""
    grade: str = ""
    records: list[Record] | None = None
    more: bool = False
    signal: Signal | None = None
    terms: list[Term] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def scope(self):
        if self.terms:
            if self.purpose not in {"risk", "combined"} or self.term != self.terms[0].term:
                raise ValueError("成绩序列与查询范围不一致")
            if any(t.number != self.terms[0].number - offset or len(t.required_failed) > t.failed
                   for offset, t in enumerate(self.terms)):
                raise ValueError("学期顺序或未通过课程数不一致")
        if self.signal and any(
            c.is_lower_bound and (not self.terms or not self.terms[0].unknown or c.actual_value > self.terms[0].failed)
            for c in self.signal.conditions
        ):
            raise ValueError("未通过门数下限缺少本期成绩依据")
        if self.purpose == "history" and self.term and self.records is None:
            raise ValueError("预警查询缺少记录列表")
        if any(r.signal.level not in LEVELS for r in self.records or []):
            raise ValueError("非触发记录")
        return self


def history_answer(data: Snapshot) -> tuple[str, bool]:
    if not data.term:
        return "无法确认查询学期，暂不能核对预警记录。", False
    if not data.records:
        return f"{data.term} 学期的联调记录中未查到已触发的学业预警。校方正式记录需另行核实。", True
    title = f"{data.term} 学期 · 学业预警触发记录（联调）"
    if data.more:
        title += f"，仅列最近 {len(data.records)} 条"
    lines = [title]
    for record in data.records:
        stamp = record.created_at.astimezone(timezone(timedelta(hours=8)))
        lines.append(f"{stamp:%Y-%m-%d %H:%M}（北京时间） · {LEVELS[record.signal.level]}风险 · "
                     f"{REVIEWS[record.review]}。{record.signal.details(history=True)}")
    return "\n".join(lines), True


def assess_term(data: Snapshot, focus: str = "", *, policy: dict[str, Clause] | None = None) -> Assessment:
    signal = data.signal
    if not data.term or (not signal and not data.terms):
        return Assessment("unknown", "缺少所查学期的学业数据，暂时无法研判风险。", False)
    as_of = f"（资料截至 {data.as_of}）" if data.as_of else ""
    title = f"{data.term} 学期 · 烽火联调试算{as_of}"
    policy = risk_policy() if policy is None else policy
    if not policy or data.source_kind == "mysql":
        return Assessment("unknown", f"{title}\n无法核实适用的风险研判办法，暂不定级。", False)
    if focus == "required_failures":
        if not data.terms:
            return Assessment("unknown", f"{title}\n缺少本期课程通过记录，无法核实必修课情况。", False)
        current = data.terms[0]
        failed = current.required_failed
        text = ("已确认未通过的必修课有" + "、".join(failed) + "。" if failed
                else "本期记录中未发现明确标为必修且未通过的课程。")
        if current.failed > len(failed):
            text += "其他未通过课程未标为必修，请核对课程性质。"
        if current.unknown:
            text += f"另有 {current.unknown} 门课程的通过状态待核实。"
        return Assessment("high" if failed else "none", f"{title}\n{text}", not current.unknown, ("required",))
    trend = grade_trend(data.terms)
    failures = failure_streak(data.terms)
    keys = ["single", "streak"]
    if data.terms and data.terms[0].required_failed:
        keys.append("required")
    if focus in {"score_trend", "failure_streak"}:
        result = trend if focus == "score_trend" else failures
        return Assessment(result.level, f"{title}\n{result.text}", result.complete,
                          ("trend",) if focus == "score_trend" else tuple(keys))
    sources = signal.sources() if signal else ()
    usable = bool(signal and signal.conditions and sources is not None)
    keys = list(sources or ()) + (keys + ["trend"] if data.terms else []) + ["grade"]
    complete = (usable and all(c.status != "insufficient_data" for c in signal.conditions)
                and trend.complete and failures.complete)
    level = strongest(signal.level if usable else "unknown", trend.level, failures.level, complete=complete)
    lines = [f"{title}\n学期综合研判 · {rating(level)}"]
    if sources is None:
        lines.append("预警规则与来源无法核对，已排除该项，仅保留独立学期信号。")
    elif not usable:
        lines.append("本学期暂无适用规则，无法核实规则预警。")
    elif signal.level in LEVELS:
        lines.append(f"命中{rating(signal.level)}预警条件，建议复核触发项和原始记录。")
    elif any(c.status == "insufficient_data" for c in signal.conditions):
        lines.append("部分预警指标待核实。")
    else:
        lines.append("未命中本次检查的学业预警规则。")
    if usable:
        lines.append(signal.details())
    lines.extend([failures.text, trend.text, "试算仅供参考，未新增预警记录。"])
    return Assessment(level, "\n".join(lines), complete, tuple(keys))


def risk_answer(data: Snapshot) -> tuple[str, bool]:
    result = assess_term(data)
    return result.text, result.complete
