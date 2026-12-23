"""Build a counselor-facing analysis from fresh, subject-bound observations."""
import asyncio
from collections.abc import Callable
from dataclasses import replace

from ..common.models import (
    ApprovedReply,
    Citation,
    ProgressStage,
    PublishedTurn,
    SessionState,
    TurnContext,
)
from ..common.session_memory import AnalysisMarker, CasePlan, SynthesisPlan
from ..intent.models import IntentSnapshot, SynthesisQuery
from ..progress import StepReporter
from .harness import Harness, ServiceUnavailable
from .memory import canonical
from .reply_model import Evidence, ReplyModel, interpret
from .session_context import TOPIC
from .synthesis_evidence import Finding, refresh

_TITLES = {
    "support": "帮扶方案草案", "conversation": "谈心谈话提纲", "comparison": "两位同学的跟进重点",
    "checklist": "已核对与待核实事项", "advice": "综合分析与跟进建议",
}
_MAX_BODY = 3200


async def _focus(findings: list[Finding], model: ReplyModel | None, request_id: str,
                 report: StepReporter | None) -> str:
    choices = tuple(dict.fromkeys(f.focus for f in findings if f.detail and f.focus))
    if not choices:
        return ""
    if not model or len(choices) < 2 or (len(choices) < 3 and sum(len(f.detail) for f in findings) < 240):
        return choices[0]
    # No student names, transcript, service text, values, or user instructions enter this call.
    evidence = Evidence("priority", "长风", "辅导员跟进重点\n" + "\n".join(choices), choices, single_action=True)
    if report:
        report("reply_model", "running")
    try:
        async with asyncio.timeout(2.5):
            summary = await interpret(model, "选择一条跟进重点作为简短摘要。", [evidence], request_id)
    except TimeoutError:
        summary = None
    if report:
        report("reply_model", "done" if summary in choices else "fallback")
    return summary if summary in choices else choices[0]


def _steps(kind: str, findings: list[Finding]) -> list[str]:
    usable = [f for f in findings if f.detail]
    if not usable or kind == "checklist":
        return []
    career = any(f.domain == "career_advice" for f in usable)
    academic = any(f.domain in {"academic_risk", "academic_review", "warning_lookup"} for f in usable)
    if kind == "conversation":
        lines = ["开场 · 先问近况和本人最想解决的一件事，说明这次谈话是为了共同寻找支持。",
                 "可以这样问", *(f"• {f.prompt}" for f in usable if f.prompt)]
        if career and academic:
            lines.append("• 如果求职准备和课程安排撞期，哪些时间必须保留？哪些事项可以调整？")
        lines.append("收尾 · 请学生选一项本周能完成的行动，约好下次见面时间和需要辅导员协调的资源。")
        return lines
    if kind == "comparison":
        return ["跟进重点", *(f"• {f.action}" for f in usable if f.action)]
    lines = ["建议安排", *(f"{i}. {f.action}" for i, f in enumerate(usable, 1) if f.action)]
    if career and academic:
        lines.append("把课程、补修和招聘时间放在同一张日历上，先标出不可调整的教学节点，再倒排面试准备时间。")
    if kind == "support":
        lines.append("跟进 · 本周由学生列出行动清单，辅导员协调所需资源。一周后一起核对进展，未解决的事项重新约定负责人和时间。")
    return lines


def _case_lines(case: CasePlan, findings: list[Finding], kind: str, citations: list[Citation]) -> list[str]:
    lines = [case.label]
    facts, assessments, gaps = [], [], list(case.gaps)
    pairs = zip(case.reads, findings, strict=True)
    for read, finding in sorted(pairs, key=lambda pair: pair[1].domain == "academic_risk"):
        if finding.gap:
            gaps.append(finding.gap)
        if not finding.detail:
            continue
        source = f"第{read.turn}轮" if read.turn else "本轮补查"
        label = f"{finding.source} · {source}"
        if finding.stamp:
            label += f" · {finding.stamp}"
        indices = []
        for citation in finding.citations:
            if citation not in citations:
                citations.append(citation)
            indices.append(f"[{citations.index(citation) + 1}]")
        line = f"• {label}　{finding.detail}" + "".join(indices)
        if finding.domain == "academic_risk":
            assessments.append(line)
        else:
            facts.append(line)
    if facts:
        lines.extend(["已核对的记录", *facts])
    if assessments:
        lines.extend(["风险研判（供辅导员复核）", *assessments])
    if gaps:
        lines.extend(["待核实", *(f"• {g}" for g in dict.fromkeys(gaps))])
    elif kind == "checklist":
        lines.append("待核实 · 本次查询未标注额外缺项，学生本人的意愿与后续变化仍需面谈确认。")
    lines.extend(_steps(kind, findings))
    return lines


async def synthesize(
    query: SynthesisQuery, plan: SynthesisPlan, question: str, context: TurnContext,
    harness: Harness | None, model: ReplyModel | None, report_stage: Callable[[ProgressStage], None] | None,
    report_step: StepReporter | None,
) -> PublishedTurn:
    if report_step:
        report_step("dispatch", "done")
    if report_stage and any(case.reads for case in plan.cases):
        report_stage("refresh_evidence")
    reads = [read for case in plan.cases for read in case.reads]
    try:
        # The pre-existing per-service concurrency limits and owner checks still apply.
        results = await asyncio.gather(*(refresh(read, context, harness) for read in reads))
    except PermissionError:
        return PublishedTurn(status="denied")
    except ServiceUnavailable:
        return PublishedTurn(status="unavailable")
    if results and all(f.unavailable for f in results):
        return PublishedTurn(status="unavailable")
    if report_stage:
        report_stage("compose_analysis")
    if report_step:
        report_step("reply_assembly", "running")
    citations = []
    refs = set()
    sections = []
    offset = 0
    partial = bool(plan.pending)
    # Never slice a risk statement mid-condition, or discard the second person's section.
    per_item = min(900, 1700 // max(1, len(reads)))
    for case in plan.cases:
        selected = []
        for finding in results[offset:offset+len(case.reads)]:
            if any(canonical(ref) != case.subject for ref in finding.refs):
                return PublishedTurn(status="denied")
            refs.update(finding.refs)
            if len(finding.detail) > per_item:
                finding = replace(finding, detail="", gap=f"{TOPIC[finding.domain]}依据较长，请单独复核完整结论。")
            selected.append(finding)
        offset += len(case.reads)
        partial |= bool(case.gaps or any(f.gap for f in selected))
        sections.append((case, selected))
    lines = [_TITLES[query.purpose] + "（联调数据，供辅导员核对）"]
    if (len(sections) == 1 and query.purpose in {"support", "conversation", "advice"}
            and (focus := await _focus(sections[0][1], model, context.request_id, report_step))):
        lines.append("本次重点 · " + focus)
    if query.purpose == "comparison":
        for case, findings in sections:
            topics = "、".join(TOPIC[f.domain] for f in findings if f.detail) or "尚缺可核验资料"
            lines.append(f"{case.label} · {topics}")
        lines.append("以下按各自可核对的资料列出，缺项不代表没有风险。")
    dates = {f.as_of[:10] for f in results if f.as_of and f.detail}
    if len(dates) > 1:
        lines.append("各来源的资料日期不同，请分别按标注时间使用。")
    for case, findings in sections:
        lines.extend(["", *_case_lines(case, findings, query.purpose, citations)])
    if plan.pending:
        lines.extend(["", "待补充的查询条件", *plan.pending])
    if not refs and results and all(not f.detail for f in results):
        status = "no_evidence"
    else:
        status = "partial" if partial else "answered"
    body = "\n".join(lines)
    if len(body) > _MAX_BODY:
        if report_step:
            report_step("reply_assembly", "needs_info")
        return PublishedTurn(
            status="needs_info", missing_fields=["intent"], approved_message=question, memory_kind="history",
            memory_sources=list(plan.sources),
            reply=ApprovedReply(message_id=context.request_id, text="本次资料较多，请分别按学生或学业、就业话题整理。"),
        )
    active = plan.cases[0].subject if len(plan.cases) == 1 and refs and query.purpose != "checklist" else None
    state = SessionState()
    if active:
        state = SessionState(
            subject_ref=active, intent_snapshot=IntentSnapshot(subject_ref=active),
            analysis={
                f.domain: AnalysisMarker(
                    as_of=f.as_of or None, version=f.version or None,
                    risk_type="graduation_delay" if read.task.known_fields.get("risk_type") == "graduation_delay" else None,
                )
                for read, f in zip(reads, sections[0][1], strict=True) if f.detail and f.refs
            },
        )
    if report_step:
        report_step("reply_assembly", "done")
    # A checklist must not replace an unresolved query as the anchor for the next clarification.
    snapshot = context.state.intent_snapshot
    preserve_pending = query.purpose == "checklist" and snapshot and (snapshot.pending_tasks or snapshot.pending_choice)
    return PublishedTurn(
        status=status, approved_message=question, memory_kind="history" if preserve_pending else "synthesis",
        memory_sources=list(plan.sources), protected_subject_refs=sorted(refs),
        session_update=None if preserve_pending else state,
        reply=ApprovedReply(message_id=context.request_id, text=body, citations=citations),
    )
