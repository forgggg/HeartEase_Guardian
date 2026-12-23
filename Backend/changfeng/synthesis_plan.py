"""Select an authorized scope and form independent, read-only queries. Never execute history text."""
from collections.abc import Callable
from typing import get_args

from ..common.session_memory import (
    AnalysisRead,
    AnalysisScope,
    CasePlan,
    SegmentEntry,
    SynthesisPlan,
    TaskDigest,
)
from ..intent.models import AnalysisDomain, IntentTask
from ..intent.registry import REGISTRY
from .session_context import MISSING, TOPIC

DOMAINS = get_args(AnalysisDomain)
MAX_READS = 10
MAX_CASES = 4


class NeedScope(ValueError):
    """A request that cannot be resolved without guessing a student or a data scope."""


def _cases(scope: AnalysisScope, rows: list[tuple[SegmentEntry, TaskDigest]]) -> list[str]:
    query = scope.query
    if query.names:
        refs = []
        for name in query.names:
            matches = {ref for _, t in rows if t.mention == name for ref in t.subjects}
            if len(matches) != 1:
                raise NeedScope("无法从本次讨论中唯一确定对应学生。请先单独查询这位学生，再继续分析。")
            refs.append(next(iter(matches)))
    elif scope.active:
        refs = [scope.active]
    else:
        refs = list(dict.fromkeys(ref for _, t in rows if t.status not in {"cancelled", "superseded"}
                                  for ref in t.subjects))
    if query.purpose == "comparison" and len(set(refs)) != 2:
        raise NeedScope("请指定本次会话中要对比的两位不同学生，或先分别查询他们的情况。")
    if len(refs) > MAX_CASES:
        raise NeedScope("本次讨论涉及较多学生，请指定要整理的学生姓名。")
    return refs


def _valid(task: IntentTask, digest: TaskDigest, ref: str) -> bool:
    spec = REGISTRY[digest.intent]
    return (task.memory_id == digest.key and task.intent == digest.intent and task.target == spec.target
            and task.subject_ref == ref and digest.subjects == [ref]
            and not (task.missing_fields or task.depends_on or task.screen_focus or task.profile_view
                     or task.roster_scope or task.synthesis or task.history_query or task.session_query)
            and set(task.known_fields) <= {"risk_type", "time_range", "academic_focus"})


def plan_synthesis(
    scope: AnalysisScope, entries: list[SegmentEntry], recover: Callable[[str, str], IntentTask | None],
) -> SynthesisPlan:
    query = scope.query
    rows = [(e, t) for e in entries for t in e.tasks if t.intent in DOMAINS and t.subjects]
    refs = _cases(scope, rows)
    sources = {}
    cases = []
    pending = []
    if query.purpose == "checklist":
        for entry in entries:
            for task in entry.tasks:
                if task.status not in {"pending", "no_evidence"}:
                    continue
                reason = "、".join(MISSING.get(k, "查询条件") for k in task.missing) or "可核验的资料"
                pending.append(f"第{entry.turn}轮的{TOPIC[task.intent]}还缺{reason}。")
                sources[entry.source_id] = None
    count = 0
    for i, ref in enumerate(refs):
        related = [(e, t) for e, t in rows if ref in t.subjects]
        if not related:
            raise NeedScope("请先在本次会话查询这位学生的学业、预警或就业情况。")
        if any(len(t.subjects) != 1 for _, t in related if t.status not in {"cancelled", "superseded"}):
            raise NeedScope("之前的结果包含多位匹配学生。请先明确个人查询对象，再安排分析。")
        label = query.names[i] if query.names else None
        mention = next(((e, t) for e, t in reversed(related)
                        if t.mention and (not label or t.mention == label)), None)
        if mention:
            label = mention[1].mention
            sources[mention[0].source_id] = None
        latest = {t.intent: (e, t) for e, t in related}
        active = [(e, t) for e, t in latest.values() if t.status in {"completed", "partial"}]
        if not active:
            raise NeedScope("未找到仍可使用的个人任务，请先查询需要分析的学生和事项。")
        label = label or f"第{active[-1][0].turn}轮的同学"
        reads, gaps = [], []
        for domain in (query.domains or DOMAINS):
            prior = latest.get(domain)
            recent = scope.recent.get(domain) if ref == scope.active else None
            if not prior and not query.domains and not recent:
                continue
            risk = query.risk_type or (recent.risk_type if recent else None)
            version = number = prior_date = None
            if prior:
                entry, digest = prior
                if digest.status in {"cancelled", "superseded"}:
                    if query.domains:
                        raise NeedScope("指定任务已取消或更正，请先重新确认查询范围。")
                    continue
                sources[entry.source_id] = None
                original = recover(entry.source_id, digest.key)
                if not original or not _valid(original, digest, ref):
                    gaps.append(f"第{entry.turn}轮的{TOPIC[domain]}缺少可独立核验的条件，请单独查询。")
                    continue
                task = original.model_copy(update={"source_turn_id": entry.source_id})
                number = entry.turn
                version = next((f.version for f in digest.evidence if f.citation is None and f.version), None)
                prior_date = next((f.as_of for f in digest.evidence if f.citation is None and f.as_of), None)
                if not prior_date and domain == "academic_review":
                    prior_date = version
                if domain == "academic_risk" and risk and task.known_fields.get("risk_type") != risk:
                    # A graduation question cannot be answered from an unrelated term-risk task.
                    prior = None
                    version = number = prior_date = None
            if not prior:
                # A new read needs an explicit domain or a revalidated, same-subject follow-up.
                spec = REGISTRY[domain]
                task = IntentTask(id="new", intent=domain, target=spec.target, subject_ref=ref,
                                  known_fields={"risk_type": risk} if domain == "academic_risk" and risk else {},
                                  data_requirements=list(spec.data))
                sources[active[-1][0].source_id] = None
            if recent and (domain != "academic_risk" or risk == recent.risk_type):
                prior_date = recent.as_of or prior_date
                version = recent.version or version
            count += 1
            if count > MAX_READS:
                raise NeedScope("需要复核的任务较多，请指定学生或缩小分析范围。")
            reads.append(AnalysisRead(task.model_copy(update={"id": f"a{count}"}), number, version, prior_date))
        if not reads and query.purpose != "checklist":
            raise NeedScope("缺少可独立复核的任务，请先单独查询该学生的学业、风险或就业情况。")
        cases.append(CasePlan(ref, label, tuple(reads), tuple(gaps)))
    if len({case.label for case in cases}) != len(cases):
        raise NeedScope("讨论中有同名学生，请先分别确认学生身份。")
    if not cases and not pending:
        raise NeedScope("本次会话还没有可分析的个人任务，请先查询学生的学业、风险或就业情况。")
    return SynthesisPlan(tuple(cases), tuple(sources), tuple(pending))
