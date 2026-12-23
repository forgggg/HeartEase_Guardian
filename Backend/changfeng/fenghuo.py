"""Bind authorized student branches to the read-only Fenghuo domain."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from ..fenghuo.assessment import Assessment, combine, rating
from ..fenghuo.program import Program, assess_program, load_program
from ..fenghuo.screening import Report
from ..wendian.plans import Plan
from ..xh.app.domain.fenghuo_policy import TITLE, VERSION, Clause, risk_policy
from ..fenghuo.signals import Snapshot, assess_term, history_answer
from ..intent.models import IntentTask
from .harness import AcademicService, StudentBranch, execute_bound, fenghuo_purpose
from ..common.models import Citation, ProgressStage


@dataclass
class Result:
    text: str
    status: Literal["answered", "partial", "no_evidence", "unavailable"]
    refs: list[str] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    unique: bool = False
    as_of: str | None = None
    brief: str = ""


def _program_brief(case: Program, result: Assessment, term: Assessment | None) -> str:
    """Keep the source assessment and its qualifications without repeating clauses and timetables."""
    if not case.plan or not case.progress or case.conflict or "gap" not in result.articles:
        return ""
    earned, minimum = case.progress.earned, case.plan.minimum
    gap = max(0, minimum - earned)
    difference = f"还差 {gap} 学分" if gap else "达到总学分门槛"
    details = [f"截至 {case.progress.as_of}，累计已获 {earned} 学分，对照最低 {minimum} 学分，{difference}。"]
    if case.requirements and case.requirements.outstanding:
        courses = case.requirements.outstanding
        titles = "、".join(f"《{course.name}》" for course in courses[:2])
        details.append(f"待完成的必修课包括{titles}，需核对补修与成绩认定时间。")
    if term:
        details.insert(0, result.text.split("\n", 1)[0])
        details.append(f"学期试算为{rating(term.level)}，不代表正式预警。")
    else:
        details.insert(0, f"毕业进度研判为{rating(result.level)}。")
    details.append("毕业设计及答辩结果待核实，不能据此确定能否按期毕业。")
    return "".join(details)


def policy_citations(policy: dict[str, Clause], keys: tuple[str, ...], plan: Plan | None = None) -> list[Citation]:
    result = []
    if plan:
        result.extend(Citation(type="graduation_plan", title=plan.title, version=plan.version,
                               source_ref=c.source_ref, locator=c.locator, quote=c.quote) for c in plan.clauses)
    result.extend(Citation(type="risk_policy", title=TITLE, version=VERSION, source_ref=policy[k].source_ref,
                           locator=policy[k].locator, quote=policy[k].quote) for k in dict.fromkeys(keys) if k in policy)
    return result


def screen_citations(batch: Report, page: int) -> list[Citation]:
    policy = risk_policy()
    if not policy:
        raise ValueError("筛查依据已失效")
    refs = {}
    for item in batch.page_items(page):
        for c in policy_citations(policy, item.articles, item.plan):
            refs[c.source_ref] = c
    return list(refs.values())


def _same_student(a: IntentTask, b: IntentTask) -> bool:
    return (a.known_fields.get("student_name") == b.known_fields.get("student_name")
            and a.subject_ref == b.subject_ref)


async def _branch(branch: StudentBranch, policy_only: bool, label: str, focus: str,
                  report: Callable[[ProgressStage], None] | None) -> Result:
    data = branch.data
    if not isinstance(data, Snapshot):
        if branch.status == "no_evidence":
            return Result("当前可查范围内未找到匹配的资料。", "no_evidence")
        return Result(f"{label}暂时无法查询。", "unavailable")
    citations = []
    as_of = data.as_of
    brief = ""
    if data.purpose == "history":
        text, complete = history_answer(data)
    else:
        policy = await asyncio.to_thread(risk_policy)
        term = None
        if data.purpose in {"risk", "combined"}:
            if report and data.terms:
                report("compare_terms")
            term = assess_term(data, focus, policy=policy)
            citations = policy_citations(policy, term.articles)
            if data.purpose == "risk":
                return Result(f"{label} · {term.text}", "answered" if term.complete else "partial",
                              [branch.subject_ref], citations, unique=True, as_of=as_of)
            if report:
                report("check_plan")
        try:
            case = await asyncio.to_thread(load_program, data, need_progress=not policy_only)
        except (KeyError, ValueError, TypeError, OSError):
            if term:
                return Result(f"{label} · {term.text}\n\n毕业资料暂不可用，未合并定级。",
                              "partial", [branch.subject_ref], citations, unique=True)
            return Result("培养方案或修读资料暂时无法读取。", "unavailable")
        if case.plan and case.progress and report:
            report("assess_graduation")
            if case.requirements and case.requirements.outstanding and focus != "required_gap":
                report("check_retake")
        result = assess_program(case, policy_only=policy_only, focus=focus, policy=policy)
        if data.purpose == "program" and case.progress:
            as_of = case.progress.as_of.isoformat()
        if term:
            aligned = bool(case.progress and data.as_of and data.as_of.split("T")[0] == case.progress.as_of.isoformat())
            result = combine(term, result, same_date=aligned)
        citations = policy_citations(policy, result.articles, case.plan)
        if not policy_only and focus not in {"required_gap", "retake_schedule"}:
            brief = _program_brief(case, result, term)
        text, complete = result.text, result.complete
    return Result(f"{label} · {text}", "answered" if complete else "partial",
                  [branch.subject_ref], citations, unique=True, as_of=as_of, brief=brief)


async def _execute(task: IntentTask, service: AcademicService, owner_id: str, request_id: str,
                   report: Callable[[ProgressStage], None] | None, *, policy_only: bool) -> Result:
    purpose = fenghuo_purpose(task)
    period = task.known_fields.get("time_range")
    if period and (period not in {"上学期", "本学期"} or purpose == "program"
                   or (purpose == "combined" and period == "上学期")):
        return Result("暂缺所查时间范围的资料，未用其他学期的数据代替。", "no_evidence")
    if not purpose:
        return Result("当前无法核实本次研判所需的适用条款。", "no_evidence")
    if report:
        report({"history": "query_warnings", "risk": "check_signals", "combined": "check_signals",
                "program": "check_plan"}[purpose])
    execution = await execute_bound(service, task, owner_id, request_id)
    if execution.resolution == "unavailable":
        return Result("烽火暂时无法查询所需资料。", "unavailable")
    if not execution.branches:
        return Result("在当前可查范围内未找到匹配学生，请核对姓名。", "no_evidence")

    topic = {"history": "预警记录", "risk": "学业风险", "program": "毕业要求", "combined": "综合风险"}[purpose]

    def label(branch: StudentBranch, index: int) -> str:
        name = branch.data.class_name if isinstance(branch.data, Snapshot) else topic
        if len(execution.branches) > 1:
            return f"匹配学生 {index}（{name}）" if name else f"匹配学生 {index}"
        return name or topic

    results = await asyncio.gather(*(
        _branch(b, policy_only, label(b, index), task.known_fields.get("risk_type", ""), report)
        for index, b in enumerate(execution.branches, 1)
    ))
    statuses = {r.status for r in results}
    return Result(
        "\n\n".join(r.text for r in results), results[0].status if len(statuses) == 1 else "partial",
        [ref for r in results for ref in r.refs], [c for r in results for c in r.citations],
        unique=len(results) == 1 and results[0].unique,
        as_of=results[0].as_of if len(results) == 1 else None,
        brief=results[0].brief if len(results) == 1 else "",
    )


async def run_fenghuo(tasks: list[IntentTask], service: AcademicService, owner_id: str, request_id: str,
                      report: Callable[[ProgressStage], None] | None) -> dict[str, Result | None]:
    """Execute a policy + assessment pair in one branch, never re-resolve a name between steps."""
    by_id = {t.id: t for t in tasks}
    combined: dict[str, IntentTask] = {}
    results = {}
    for task in tasks:
        if not task.depends_on:
            continue
        parent = by_id.get(task.depends_on[0])
        if (len(task.depends_on) == 1 and parent and parent.id not in combined and parent.intent == "policy_lookup"
                and fenghuo_purpose(parent) == "program" and _same_student(parent, task)
                and task.intent == "academic_risk" and fenghuo_purpose(task) in {"program", "combined"}
                and not task.known_fields.get("time_range")):
            combined[parent.id] = task
            results[task.id] = None  # Render both steps once, grouped under the same student.
        else:
            results[task.id] = Result("缺少同一学生的适用条款，未继续研判。", "partial")
    ready = [t for t in tasks if not t.depends_on]
    answers = await asyncio.gather(*(
        _execute(combined.get(t.id, t), service, owner_id, request_id, report,
                 policy_only=t.intent == "policy_lookup" and t.id not in combined)
        for t in ready
    ))
    results.update(zip((t.id for t in ready), answers, strict=True))
    return results
