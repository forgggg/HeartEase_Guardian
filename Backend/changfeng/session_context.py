"""Deterministic, purpose-limited projections of already reauthorized session records."""
import re
from collections import Counter
from dataclasses import dataclass
from itertools import groupby

from ..campus_queries import VIEW_LABELS
from ..common.models import HistoryItem
from ..common.session_memory import SegmentEntry, TaskDigest
from ..intent.models import SessionQuery

TOPIC = {
    "student_lookup": "学生信息", "academic_review": "学业情况", "academic_risk": "学业风险",
    "career_advice": "就业建议", "warning_lookup": "预警记录", "todo_lookup": "待办事项",
    "policy_lookup": "制度与培养方案", "rewrite_reply": "答复改写", "unclear": "查询事项",
    "writing_assist": "文案起草", "general_qa": "通用问答", "product_help": "使用帮助",
}
STATE = {"completed": "已完成", "partial": "部分完成", "pending": "待补充", "no_evidence": "暂无依据",
         "superseded": "已被后续条件替代", "cancelled": "已取消"}
MISSING = {"student_name": "学生姓名", "policy_topic": "制度主题", "policy_scope": "适用年级和专业",
           "roster_scope": "所带学生范围和查询字段",
           "query_fields": "想查看的名单字段",
           "reply_reference": "要改写的答复", "intent": "要查询的事项"}
_UNRESOLVED = re.compile(r"待(?:进一步)?(?:确认|核实|核对|补充)|尚未确认|仍需核实|暂缺|未提供|暂无法|暂无分学期")
_TERMINAL = {"cancelled", "superseded"}
_DIRECTORY_TOPICS = {
    "roster": "所带学生名单",
    "roster_names": "所带学生名单（姓名）",
    "directory": "学生名录",
    "class_name": "班级", "major": "专业", "class_major": "班级和专业",
    **{key: VIEW_LABELS[key] for key in ("profile", "phone", "email", "contacts", "student_id")},
}
_ROSTER_CLARIFICATION = re.compile(
    r"(?:学生|同学|班级|班里|班上).{0,8}(?:有谁|哪些人|姓名|名字|名单|名册)"
    r"|(?:名单|名册|列出|列一下).{0,8}(?:学生|同学)"
)


def directory_question_summary(item: HistoryItem, turn: int) -> str | None:
    """Summarize a reauthorized directory question without reprinting an identifying request."""
    topic = _DIRECTORY_TOPICS.get(item.profile_view)
    # An unresolved roster question has no profile view yet. This label is for display only.
    if topic:
        return f"第{turn}轮 · {topic}（仅列主题）"
    if item.status == "needs_info" and (
        {"roster_scope", "query_fields"}.intersection(item.missing_fields)
        or "intent" in item.missing_fields and _ROSTER_CLARIFICATION.search(item.message or "")
    ):
        return f"第{turn}轮 · 学生名单（待确认，仅列主题）"
    return None


def has_unresolved(text: str) -> bool:
    return bool(_UNRESOLVED.search(text))


@dataclass(frozen=True)
class Projection:
    text: str
    # A restoration always points to one inspected task, never to text instructions.
    restore: tuple[SegmentEntry, TaskDigest] | None = None
    clarify: bool = False


def _label(task: TaskDigest) -> str:
    return " ".join(filter(None, (TOPIC[task.intent], task.scope)))


def _excerpt(item: HistoryItem, *, pending: bool) -> str:
    if not item.reply or item.profile_view or item.roster_screen:
        return ""
    # Keep whole statements and their qualifiers. Never shorten a conditional conclusion.
    lines = [line.strip() for line in item.reply.text.splitlines() if line.strip()]
    lines = [line for line in lines if not line.startswith("以下为本地联调样例")]
    if pending:
        lines = [line for line in lines if _UNRESOLVED.search(line)]
    text = " ".join(lines)
    return text if len(text) <= 160 else ""


def _matching(query: SessionQuery, entries: list[SegmentEntry]) -> list[tuple[SegmentEntry, TaskDigest]]:
    identities = {ref for entry in entries for t in entry.tasks if t.mention == query.name
                  for ref in t.subjects} if query.name else set()
    return [(e, t) for e in entries for t in e.tasks if (not query.topic or t.intent == query.topic)
            and (not query.period or query.period in (t.scope or "").split())
            and (not query.metric or query.metric in (t.scope or "").split())
            and (not query.name or identities.intersection(t.subjects))]


class ContextManager:
    """A bounded set of past turns for local formatting. Never added to a model conversation."""
    max_sources = 48
    max_characters = 3000

    def project(self, query: SessionQuery, entries: list[SegmentEntry], items: dict[str, HistoryItem],
                *, truncated: bool) -> Projection:
        if query.operation == "restore":
            return self._restore(query, entries, truncated)
        if query.operation in {"answer", "rewrite", "question"}:
            if not entries:
                return Projection("本次会话中没有可查看的指定轮次。请核对轮次。")
            return self._message(query, entries[0], items[entries[0].source_id])
        return self._summary(query, entries, items, truncated)

    @staticmethod
    def _restore(query: SessionQuery, entries: list[SegmentEntry], truncated: bool) -> Projection:
        matches = _matching(query, entries)
        active = [(e, t) for e, t in matches if t.status not in _TERMINAL]
        if not active:
            return Projection("本次会话中没有匹配的可恢复任务。请说明学生姓名和要查询的事项。", clarify=True)
        if matches[-1][1].status in _TERMINAL:
            return Projection("指定任务已取消或条件已更正，请重新说明要查询的事项。", clarify=True)
        subjects = {ref for _, task in active for ref in task.subjects}
        if len(subjects) > 1 or truncated:
            return Projection("无法唯一确定要继续的学生。请指定只涉及一位同学的轮次，或重新说明姓名和事项。", clarify=True)
        topics = {task.intent for _, task in active}
        if len(topics) > 1 or (query.turn and len(active) > 1):
            options = "、".join(sorted(TOPIC[topic] for topic in topics))
            return Projection(f"有多项可选任务（{options}）。请说明要继续的具体话题和轮次。", clarify=True)
        return Projection("", restore=active[-1])

    def _message(self, query: SessionQuery, entry: SegmentEntry, item: HistoryItem) -> Projection:
        label = f"第{entry.turn}轮"
        if (query.topic or query.name or query.period) and not _matching(query, [entry]):
            return Projection(f"{label}与指定的学生或话题不匹配，请核对轮次。", clarify=True)
        if query.operation == "question":
            if summary := directory_question_summary(item, entry.turn):
                return Projection(summary)
            text, title = item.message, "提问"
        else:
            if item.profile_view or item.roster_screen:
                return Projection(f"{label}涉及受限的资料展示，请在原消息中查看。")
            if (query.name or query.topic) and len(entry.tasks) > 1:
                return Projection(f"{label}包含多个任务，无法单独提取指定部分。请查看原答复。")
            text, title = item.reply.text, "当时的答复"
            if query.operation == "rewrite":
                if (len({ref for t in entry.tasks for ref in t.subjects}) > 1
                        or (item.derived and len({r.split(":")[-1] for r in item.protected_subject_refs}) > 1)):
                    return Projection(f"{label}涉及多位同学，请指定只涉及一位同学的答复。", clarify=True)
                # Reorganize the complete approved text without sending it to a generator.
                parts = [p.strip() for p in re.split(r"\n+|(?<=[。！？])(?=[^”」』\]】])", text) if p.strip()]
                text = "\n".join(f"• {part}" for part in parts)
                title = "答复整理（保留当时的条件，未重新查询）"
                if query.brief:
                    # Keep the sample label and never drop a qualifier to meet a length request.
                    if parts and parts[0] == "以下为本地联调样例。":
                        title = "答复整理（本地联调样例，未重新查询）"
                        parts = parts[1:]
                    if len(parts) <= 2 and parts:
                        text = "".join(parts)
                    else:
                        title += "\n两句话难以保留所有限定条件，以下按原意分项整理。"
        if not text or len(text) > self.max_characters - 80:
            return Projection(f"{label}内容较长，请在本次会话中查看原消息。")
        return Projection(f"{label}{title}\n{text}")

    def _summary(self, query: SessionQuery, entries: list[SegmentEntry], items: dict[str, HistoryItem],
                 truncated: bool) -> Projection:
        op = query.operation
        pending = op == "pending"
        lines = []
        aliases = {ref: task.mention for entry in entries for task in entry.tasks
                   if task.mention for ref in task.subjects}
        labels = {}
        for entry in entries:
            for task in entry.tasks:
                for ref in task.subjects:
                    labels.setdefault(ref, aliases.get(ref) or f"第{entry.turn}轮的同学")
        if op == "subjects":
            for name in dict.fromkeys(labels.values()):
                refs = {ref for ref, label in labels.items() if label == name}
                topics = dict.fromkeys(TOPIC[t.intent] for e in entries for t in e.tasks if refs.intersection(t.subjects))
                suffix = f"（{len(refs)} 位，不能自动合并）" if len(refs) > 1 else ""
                lines.append(f"{name}{suffix} · {'、'.join(topics)}")
        else:
            for _, segment in groupby(entries, key=lambda e: e.segment):
                # Collapse repeated reads only within six-turn segments, after authorization.
                selected = {}
                for entry in segment:
                    for task in entry.tasks:
                        repeat = (op == "summary" and task.status == "completed" and len(task.subjects) == 1
                                  and task.intent in {"academic_review", "career_advice", "warning_lookup"})
                        key = ((task.subjects[0], task.intent, task.scope) if repeat
                               else (entry.turn, task.local_id))
                        selected[key] = entry, task
                for entry, task in sorted(selected.values(), key=lambda pair: pair[0].turn):
                    item = items[entry.source_id]
                    if task.status in _TERMINAL and op != "tasks":
                        continue
                    if pending and task.status == "completed":
                        continue
                    who = "、".join(dict.fromkeys(labels[ref] for ref in task.subjects))
                    desc = " · ".join(filter(None, (who, _label(task), STATE[task.status])))
                    if task.missing and task.status not in _TERMINAL:
                        desc += "，请补充" + "、".join(MISSING.get(k, "条件") for k in task.missing)
                    elif op != "tasks" and len(entry.tasks) == 1:
                        quote = _excerpt(item, pending=pending)
                        if quote:
                            desc += f"。当时答复中提到「{quote}」"
                        elif task.status == "partial":
                            desc += "，请核对原答复中的缺项"
                    if any(f.citation is not None for f in task.evidence):
                        desc += "（依据见原答复）"
                    lines.append(f"第{entry.turn}轮 · {desc}")
        heading = {"summary": "本次会话摘要", "pending": "本次会话待确认事项",
                   "subjects": "本次会话讨论过的学生", "tasks": "本次会话任务记录"}[op]
        if not lines:
            return Projection("本次会话中暂时没有可查看的" + {
                "pending": "待确认事项", "subjects": "学生讨论记录", "summary": "讨论内容", "tasks": "任务记录",
            }[op] + "。")
        if entries:
            heading += f"（第{entries[0].turn}至{entries[-1].turn}轮内的可查看记录）"
        if op == "summary":
            active = [t for e in entries for t in e.tasks if t.status not in _TERMINAL]
            counts = Counter(t.status for t in active)
            topics = "、".join(dict.fromkeys(TOPIC[t.intent] for t in active))
            heading += f"\n讨论了{topics}。"
            heading += "，".join(f"{STATE[state]} {n} 项" for state, n in counts.items()) + "。"
            heading += "\n以下是当时的结果，每六轮合并重复查询，未重新取数。"
        remaining = self.max_characters - len(heading) - 64
        kept = []
        for line in reversed(lines):
            if len(line) + 1 > remaining:
                truncated = True
                break
            kept.append(line)
            remaining -= len(line) + 1
        if truncated:
            heading += "\n这里只列出最近的部分内容，可按轮次查看原消息。"
        return Projection("\n".join([heading, *reversed(kept)]))
