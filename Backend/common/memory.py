"""Owner-bound access to business context and separately requested question history."""
import re
from dataclasses import dataclass
from functools import partial

from starlette.concurrency import run_in_threadpool

from ..campus_queries import group_read, profile_read
from ..changfeng.memory import MemoryManager, canonical
from ..changfeng.profile import roster_context
from ..changfeng.session_context import directory_question_summary
from ..changfeng.synthesis_plan import NeedScope, plan_synthesis
from ..intent.clarifications import previous_field_reply
from ..intent.models import HistoryQuery, IntentResult, SessionQuery, SynthesisQuery
from ..intent.service import clarification_for
from .history import HistoryService
from .identity import Login
from .model_policy import model_text
from .models import ApprovedReply, PublishedTurn, SendMessage, SessionState, TurnContext
from .session_memory import AnalysisScope, SynthesisPlan
from .store import Turn

_TOPICS = {
    "学业": "学业|学习|学期|课程|成绩|平均分|均分|绩点|学分|考勤|缺勤|挂科",
    "就业": "就业|求职|工作|招聘|岗位|实习|职业|简历|面试",
    "预警": "预警|风险|警告|延毕", "毕业": "毕业|延毕|培养方案",
    "学生信息": "学生信息|基本信息|个人信息|画像|学籍|学号|班级|电话|手机|邮箱",
    "待办": "待办|待复核|待处理",
}


@dataclass(frozen=True)
class MemoryService:
    history: HistoryService
    manager: MemoryManager

    async def context(self, login: Login, turn: Turn, original: SendMessage, question: str) -> TurnContext:
        owner = login.principal.actor_id
        snapshot = await run_in_threadpool(
            self.history.storage.snapshot, owner, turn.session_id, self.manager.window_size,
        )
        recent = snapshot.history
        read, group = profile_read(question), group_read(question)
        # Exact retries of legacy misclassified reads keep their existing narrow exception.
        while recent and ((read and not read.name) or (group and group.previous)):
            previous = recent[-1]
            if (not previous.result or (previous.result.status, previous.result.review_reason) not in {
                ("revise", "remove_personal_data"), ("blocked", "raw_profile_followup"),
            } or not previous.is_retry_of(original)):
                break
            recent = recent[:-1]
        index = self.manager.anchor([item.result.memory_kind for item in recent])
        state = SessionState()
        items = []
        unavailable = False
        if index is not None and recent[index].result.memory_kind in {"task", "synthesis"}:
            source = recent[index]
            item, = await self.history.history_items(owner, [source], turn.request_id)
            unavailable = item.status == "unavailable" and source.result.reply is not None
            intent = snapshot.state.intent_snapshot
            if item.reply and (not intent or intent.source_turn_id in {None, source.request_id}):
                state = snapshot.state
                # "上条答复" and previous-group reads still require the immediate predecessor.
                if index == len(recent) - 1 and source.result.memory_kind == "task":
                    items = [item]
                # A server-issued field question can refer only to the batch
                # immediately before that question. Never search for an older
                # accessible roster or let a new request inherit this exception.
                if (index > 0 and intent and intent.source_turn_id == source.request_id
                        and item.status == "needs_info" and source.result.memory_kind == "task"
                        and previous_field_reply(intent.pending_clarification, question)
                        and intent.pending_group_turn_id == recent[index - 1].request_id
                        and recent[index - 1].result.memory_kind == "task"):
                    batch, = await self.history.history_items(owner, [recent[index - 1]], turn.request_id)
                    unavailable = batch.status == "unavailable"
                    if roster_context(batch) == "listed":
                        items = [batch]
        return TurnContext(
            owner, turn.request_id, turn.session_id, snapshot.version, state, items, login.principal,
            lookup_questions=partial(self.lookup_questions, login, turn, question),
            context_unavailable=unavailable,
            roster_context=roster_context(items[0]) if items else None,
            session_operation=partial(self.session_operation, login, turn, question),
            prepare_synthesis=partial(self.prepare_synthesis, login, turn, question, state, unavailable),
        )

    @staticmethod
    def _clarify(turn: Turn, question: str, text: str) -> PublishedTurn:
        return PublishedTurn(
            status="needs_info", missing_fields=["student_name"], approved_message=question,
            memory_kind="boundary", session_update=SessionState(),
            reply=ApprovedReply(message_id=turn.request_id, text=text),
        )

    async def prepare_synthesis(
        self, login: Login, turn: Turn, question: str, state: SessionState, unavailable: bool,
        query: SynthesisQuery,
    ) -> PublishedTurn | SynthesisPlan:
        single = query.purpose not in {"comparison", "checklist"}
        if single and not query.names and not state.subject_ref:
            if unavailable:
                return PublishedTurn(status="unavailable")
            return self._clarify(turn, question, "请说明要跟进哪位同学，或先查询这位学生的学业、风险或就业情况。")
        scope = AnalysisScope(query, state.subject_ref if single else None, state.analysis if single else {})
        return await self.session_operation(login, turn, question, scope)

    async def session_operation(
        self, login: Login, turn: Turn, question: str, query: SessionQuery | AnalysisScope,
    ) -> PublishedTurn | IntentResult | SynthesisPlan:
        owner = login.principal.actor_id
        self.history.auth.check(login)
        storage = self.history.storage
        context = self.manager.context
        entries = await run_in_threadpool(storage.memory_entries, owner, turn, query, context.max_sources + 1)
        truncated = len(entries) > context.max_sources
        analysis = isinstance(query, AnalysisScope)
        if analysis and truncated:
            return self._clarify(turn, question, "需要核对的历史较多，请指定要分析的学生和事项。")
        entries = entries[-context.max_sources:]
        sources = await run_in_threadpool(storage.sources, owner, turn.request_id,
                                          [e.source_id for e in entries]) if entries else []
        if len(sources) != len(entries):
            return PublishedTurn(status="unavailable")
        kinds = {"task"}
        if not analysis and query.operation in {"question", "answer", "rewrite"}:
            kinds.add("synthesis")
        originals = [s for s in sources if s.result and s.result.memory_kind in kinds]
        items = await self.history.history_items(owner, originals, turn.request_id)
        self.history.auth.check(login)
        if any(i.status == "unavailable" for i in items):
            return PublishedTurn(status="unavailable")
        if (analysis or query.turn or query.operation == "restore") and any(i.status == "denied" for i in items):
            return PublishedTurn(status="denied")
        visible = {i.request_id: i for i in items if i.reply and i.message}
        entries = [e for e in entries if e.source_id in visible]
        for entry in entries:
            original = visible[entry.source_id]
            refs = {canonical(r) for r in original.protected_subject_refs}
            if any(not refs.issuperset(t.subjects) or
                   (t.mention and t.mention not in original.message and t.mention not in original.reply.text)
                   for t in entry.tasks):
                return PublishedTurn(status="denied")
        if analysis:
            try:
                plan = await run_in_threadpool(plan_synthesis, query, entries, partial(storage.recover_task, owner, turn))
            except NeedScope as exc:
                return self._clarify(turn, question, str(exc))
            self.history.auth.check(login)
            return plan
        projected = context.project(query, entries, visible, truncated=truncated)
        if projected.restore:
            entry, digest = projected.restore
            task = await run_in_threadpool(storage.recover_task, owner, turn, entry.source_id, digest.key)
            self.history.auth.check(login)
            if (task and task.memory_id == digest.key and task.intent == digest.intent
                    and task.intent in {"academic_review", "academic_risk", "career_advice", "warning_lookup"}
                    and not (task.depends_on or task.profile_view or task.screen_focus or task.roster_scope)
                    and "student_name" not in task.known_fields
                    and ((task.subject_ref and digest.subjects == [task.subject_ref])
                         or (not digest.subjects and not task.subject_ref and task.missing_fields == ["student_name"]))):
                task = task.model_copy(update={"source_turn_id": entry.source_id, "id": "t1"})
                return IntentResult(status="matched", tasks=[task], path="session", context_relation="restoration",
                                    clarification=clarification_for([task]))
            body = "该轮没有唯一可续查的个人任务，请重新说明学生姓名和查询事项。"
            clarify = True
        else:
            body, clarify = projected.text, projected.clarify
        boundary = clarify and query.operation == "restore"
        return PublishedTurn(
            status="needs_info" if clarify else "answered", approved_message=question,
            missing_fields=["intent"] if clarify else [], memory_kind="boundary" if boundary else "history",
            session_update=SessionState() if boundary else None,
            memory_sources=[e.source_id for e in entries],
            reply=ApprovedReply(message_id=turn.request_id, text=model_text(body)),
        )

    async def lookup_questions(self, login: Login, turn: Turn, question: str, query: HistoryQuery) -> PublishedTurn:
        owner = login.principal.actor_id
        self.history.auth.check(login)
        snapshot = await run_in_threadpool(self.history.storage.snapshot, owner, turn.session_id)
        if snapshot.version != turn.version:
            return PublishedTurn(status="unavailable")
        turn_numbers = {old.request_id: n for n, old in enumerate(snapshot.history, 1)}
        candidates = [old for old in snapshot.history if old.result and old.result.memory_kind in {"task", "synthesis"}
                      and (old.result.status == "denied" or (old.result.reply and old.result.approved_message))]
        label = f"与{query.topic}相关的" if query.topic else ""
        if query.position:
            # Resolve an ordinal before checking visibility. Never silently substitute
            # an earlier student for the one whose question is now inaccessible.
            n = query.position
            candidates = candidates[-1:] if n == -1 else candidates[n-1:n]
            label = "上一条" if n == -1 else f"第{n}条"
        elif query.first:
            candidates = candidates[:query.first]
        elif query.recent:
            candidates = candidates[-query.recent:]
        # Reuse the replay ACLs, never the display projection with appended contact fields.
        items = await self.history.history_items(owner, candidates, turn.request_id)
        self.history.auth.check(login)
        if any(item.status == "unavailable" for item in items):
            return PublishedTurn(status="unavailable")
        if query.position and items and items[0].status == "denied":
            return PublishedTurn(status="denied")
        visible = [item for item in items if item.reply and item.message]
        if query.topic:
            visible = [item for item in visible if re.search(_TOPICS[query.topic], item.message)]
        # Keep output review bounded. Don't quote just the first half of a condition.
        lines = []
        refs = []
        remaining = 3000
        for item in (visible[:50] if query.first else reversed(visible[-50:])):
            text = directory_question_summary(item, turn_numbers[item.request_id]) or " ".join(
                model_text(item.message).split()
            )
            if len(text) > 2800:
                text = "这条提问较长，请在本次会话中向上查看。"
            if len(text) + 8 > remaining:
                break
            lines.append(text)
            refs.append(item.request_id)
            remaining -= len(text) + 8
        if lines:
            if not query.first:
                lines.reverse()
            if query.position:
                heading = f"您在本次会话中的{label}提问如下。"
            elif query.topic:
                heading = f"本次会话中可查看的提问里，有 {len(lines)} 条提到了{query.topic}。"
            else:
                heading = f"以下是您在本次会话中{'前' if query.first else '最近'} {len(lines)} 条可查看的提问。"
            body = "\n".join([heading, *(f"{i}. {line}" for i, line in enumerate(lines, 1))])
            if len(lines) < len(visible):
                body += "\n这里只列出部分提问，您也可以指定第几条。"
        else:
            body = f"本次会话中暂时没有可查看的{label}提问。"
        return PublishedTurn(
            status="answered", approved_message=question, memory_kind="history", memory_sources=refs,
            reply=ApprovedReply(message_id=turn.request_id, text=body),
        )
