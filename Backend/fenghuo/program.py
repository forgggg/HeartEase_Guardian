"""Graduation checks operate on cumulative progress, never semester credits."""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ..wendian.plans import MAJORS, Plan, find_plan
from ..xh.app.domain.fenghuo_policy import Clause, risk_policy
from .assessment import Assessment, rating, strongest
from .graduation import Requirements, read_requirements
from .signals import Snapshot

MOCK = Path(__file__).resolve().parents[2] / "data/mock"


@dataclass(frozen=True)
class Progress:
    earned: int
    as_of: date


@dataclass(frozen=True)
class Program:
    plan: Plan | None = None
    progress: Progress | None = None
    conflict: bool = False
    requirements: Requirements | None = None


def _context(root: Path, student_id: str) -> dict | None:
    data = json.loads((root / "wendian/student_contexts.json").read_text(encoding="utf-8"))
    if data["data_source"] != "mock":
        raise ValueError("画像目录来源错误")
    return data["students"].get(student_id)


def _plan(root: Path, row: dict, as_of: date | None = None) -> Plan | None:
    return find_plan(row["major_id"], row["cohort"], row["program_type"],
                     path=root / "wendian/documents.json", today=as_of)


def visible_plans(student_ids: set[str], *, root: Path = MOCK) -> set[tuple[str, str, str, str, str]]:
    # Called only after the service has reauthorized all protected subject IDs.
    return {
        (plan.version, plan.title, clause.locator, clause.source_ref, clause.quote)
        for sid in student_ids if (row := _context(root, sid)) and (plan := _plan(root, row))
        for clause in plan.clauses
    }


def load_program(data: Snapshot, *, need_progress: bool, root: Path = MOCK) -> Program:
    if data.purpose not in {"program", "combined"} or data.source_kind not in {"excel", "mock"}:
        return Program()
    row = _context(root, data.student_id)
    if (not row or not data.class_name or data.class_name != row["class_name"]
            or data.grade.removesuffix("级") != str(row["cohort"])
            or not data.major or MAJORS.get(row["major_id"]) != data.major
            or row["program_type"] != "undergraduate"):
        return Program()
    plan = _plan(root, row)
    progress = row.get("graduation_progress")
    if not need_progress or not progress:
        return Program(plan)
    earned = progress.get("total_earned_credits")
    if (progress.get("credit_scope") != "program_cumulative" or progress.get("source") != "synthetic"
            or type(earned) is not int or earned < 0):
        return Program(plan)
    as_of = date.fromisoformat(progress["as_of"])
    if as_of > date.today() or (plan and _plan(root, row, as_of) != plan):
        return Program(plan, conflict=True)
    # The local counselor profile and the WenDian fixture must describe one snapshot.
    profile = json.loads((root / "counselor_profiles.json").read_text(encoding="utf-8")).get(data.student_id)
    if profile:
        other = profile["progress"]
        if (profile["as_of"] != as_of.isoformat() or other["earned"] != earned
                or (plan and (other["minimum"], other["plan"]) != (plan.minimum, plan.version))):
            return Program(plan, conflict=True)
    details = read_requirements(root / "fenghuo/graduation.json", data.student_id,
                                plan.version, as_of, earned) if plan else None
    return Program(plan, Progress(earned, as_of), requirements=details)


def assess_program(case: Program, *, policy_only: bool = False,
                   include_policy: bool = True, focus: str = "",
                   policy: dict[str, Clause] | None = None) -> Assessment:
    plan, progress = case.plan, case.progress
    lines = []
    level = "unknown"
    complete = False
    focused = focus in {"required_gap", "retake_schedule"}
    if plan and include_policy:
        lines.append(f"问典联调样例 · 《{plan.title}》")
        if not focused and focus != "combined":
            lines.extend(f"{c.locator}　{c.quote}" for c in plan.clauses)
    if not plan:
        lines.append("未能核实唯一适用的培养方案，暂不能判断毕业要求。")
    if policy_only:
        return Assessment(level, "\n".join(lines), bool(plan))
    policy = risk_policy() if policy is None else policy
    if not policy:
        lines.append("未核实有效的风险研判办法，暂不评定延毕风险。")
        return Assessment("unknown", "\n".join(lines), False)
    keys = []
    if case.conflict:
        lines.append("画像与累计修读记录不一致，请先核对资料版本和学分。")
    elif not progress:
        lines.append("缺少可核实的累计修读进度，无法计算学分差额或判断延毕风险。")
    else:
        facts = f"截至 {progress.as_of}，累计已获 {progress.earned} 学分"
        if not plan:
            lines.append(facts + "。暂不能计算差额或判断延毕风险。")
        else:
            keys.append("gap")
            if case.requirements and case.requirements.outstanding and focus != "required_gap":
                keys.append("window")
            gap = max(0, plan.minimum - progress.earned)
            difference = f"还差 {gap} 学分" if gap else "已达到总学分门槛"
            lines.append(f"{facts}，对照最低 {plan.minimum} 学分，{difference}。")
            if case.requirements:
                detail = case.requirements.assess(plan.required, gap, show_dates=focus != "required_gap")
                lines.append(detail.text)
                complete = detail.complete
                level = strongest("medium" if gap else "none", detail.level,
                                  complete=False)  # The mock still lacks the final defense result.
            else:
                lines.append(f"必修学分要求 {plan.required}，缺少匹配的必修课明细和补修排期，需核实。")
                level = "medium" if gap else "unknown"
            if not focused:
                if gap:
                    lines.append("若毕业审核前未能补足并完成成绩认定，存在延毕风险。")
                lines.append("毕业设计及答辩结果仍待核实，现有资料不足以确定能否按期毕业。")
                lines.insert(0, f"延毕研判 · {rating(level)}（模拟快照 {progress.as_of}）")
    return Assessment(level, "\n".join(lines), complete, tuple(keys))


def program_answer(case: Program, *, policy_only: bool = False,
                   include_policy: bool = True) -> tuple[str, bool]:
    result = assess_program(case, policy_only=policy_only, include_policy=include_policy)
    return result.text, result.complete
