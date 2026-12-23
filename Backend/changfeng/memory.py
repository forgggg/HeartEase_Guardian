"""Short-term context policy shared by the Harness and the standalone preview."""
from collections.abc import Sequence
from dataclasses import dataclass

from ..common.models import Citation, PublishedTurn, SessionState
from ..common.session_memory import FactRef, TaskDelta, TaskDigest
from ..intent.models import ActiveTask, IntentChoice, IntentResult, IntentSnapshot, IntentTask
from .session_context import ContextManager, has_unresolved


@dataclass(frozen=True)
class Observation:
    status: str
    refs: Sequence[str] = ()
    citations: Sequence[Citation] = ()
    version: str | None = None
    unique: bool = True
    as_of: str | None = None


def canonical(ref: str) -> str:
    if ref.startswith(("xh:", "pc:")):
        return "student:" + ref.partition(":")[2]
    return ref


def _resume(task: IntentTask, observation: Observation, subjects: list[str]) -> IntentTask | None:
    if (task.intent not in {"academic_review", "career_advice", "academic_risk", "warning_lookup"}
            or task.profile_view or task.screen_focus or task.roster_scope or task.depends_on
            or not observation.unique):
        return None
    if task.missing_fields != ["student_name"] and (task.missing_fields or len(subjects) != 1):
        return None
    fields = {k: v for k, v in task.known_fields.items() if k in {"time_range", "academic_focus", "risk_type"}}
    return IntentTask(
        id=task.id, intent=task.intent, target=task.target, known_fields=fields,
        subject_ref=subjects[0] if subjects else None, data_requirements=task.data_requirements,
        metric=task.metric, missing_fields=task.missing_fields, memory_id=task.memory_id,
    )


class MemoryManager:
    """Stateless across requests. No raw history, student directory or database access."""

    window_size = 6
    context = ContextManager()

    @staticmethod
    def capture(plan: IntentResult, snapshot: IntentSnapshot, published: PublishedTurn) -> None:
        """Stage semantics with the candidate reply. Only the backend can commit them after review."""
        if not published.reply or published.memory_kind != "task" or not published.session_update:
            return
        question = plan.clarification
        if question and question.repeat:
            # Do not renew the original prompt's lifetime, copy its subject or create another open task.
            published.memory_kind = "courtesy"
            published.session_update = None
            return
        state = published.session_update
        updated = state.intent_snapshot or IntentSnapshot()
        if question and question.pending and published.status in {"needs_info", "partial"}:
            updated.pending_clarification = question.pending
            if question.pending.scope == "previous_group":
                updated.pending_group_turn_id = snapshot.source_turn_id
            if plan.context_relation == "negation":
                updated.pending_choice_id = snapshot.pending_choice_id
        elif (published.status in {"answered", "partial"} and len(plan.tasks) == 1
              and (task := plan.tasks[0]).query and not task.screen_focus
              and (task.query.operation == "list" or updated.subject_ref or task.intent in {"todo_lookup", "policy_lookup"})):
            updated.active_task = ActiveTask(
                topic=task.intent, query=task.query,
                status="completed" if published.status == "answered" else "partial",
            )
        else:
            return
        state.intent_snapshot = updated

    @staticmethod
    def bind_ids(plan: IntentResult, snapshot: IntentSnapshot, request_id: str) -> None:
        pending = {task.id: task.memory_id for task in snapshot.pending_tasks}
        for i, task in enumerate(plan.tasks):
            prior = None
            choice = snapshot.pending_choice
            if (i == 0 and snapshot.pending_clarification and task.intent == "student_lookup"
                    and snapshot.pending_clarification.topic == "student_lookup"
                    and plan.context_relation in {"selection", "confirmation", "supplement", "correction"}
                    and (task.roster_scope or task.profile_view == "roster")):
                prior = snapshot.pending_choice_id
            elif (i == 0 and choice and task.intent in choice.options and not task.subject_ref
                    and (task.known_fields.get("student_name") == choice.student_name
                         or not choice.student_name and plan.context_relation == "supplement")):
                prior = snapshot.pending_choice_id
            elif plan.context_relation == "supplement":
                prior = pending.get(task.resume_task_id or task.id)
            elif plan.context_relation == "restoration" and task.missing_fields:
                prior = task.memory_id
            task.memory_id = prior or f"{request_id}:{task.id}"

    @staticmethod
    def deltas(
        plan: IntentResult, snapshot: IntentSnapshot, published: PublishedTurn, observations: dict[str, Observation],
    ) -> list[TaskDelta]:
        if not published.reply or published.memory_kind != "task":
            return []
        if plan.context_relation == "cancellation":
            if snapshot.pending_choice_id:
                return [TaskDelta(digest=TaskDigest(
                    key=snapshot.pending_choice_id, local_id="choice", intent="unclear", status="cancelled",
                ))]
            previous = snapshot.pending_tasks or ([snapshot.last_student_task] if snapshot.last_student_task else [])
            return [TaskDelta(digest=TaskDigest(
                key=t.memory_id, local_id=t.id, intent=t.intent, status="cancelled",
            )) for t in previous if t.memory_id]
        keys = {t.id: t.memory_id for t in plan.tasks}
        deltas = []
        updated = published.session_update.intent_snapshot if published.session_update else None
        if updated and (updated.pending_choice or (updated.pending_clarification and not plan.tasks)):
            updated.pending_choice_id = updated.pending_choice_id or next(
                (t.memory_id for t in plan.tasks if t.intent == "unclear"), None,
            )
            if not updated.pending_choice_id:
                updated.pending_choice_id = f"{published.reply.message_id}:choice"
            if not any(t.intent == "unclear" for t in plan.tasks):
                prompt = updated.pending_clarification
                deltas.append(TaskDelta(digest=TaskDigest(
                    key=updated.pending_choice_id, local_id="choice", intent=(prompt.topic if prompt else None) or "unclear",
                    status="pending", missing=list(prompt.missing_fields) if prompt else ["intent"], clarification=prompt,
                )))
        for task in plan.tasks:
            # A batch is one operation. Never build an individual index from a roster.
            batch = task.screen_focus or task.roster_scope or task.profile_view in {"roster", "directory"}
            observed = observations.get(task.id)
            if observed is None:
                observed = (Observation(published.status, published.protected_subject_refs, published.reply.citations)
                            if len(plan.tasks) == 1 else Observation("partial"))
            refs = set(observed.refs).intersection(published.protected_subject_refs)
            subjects = [] if batch else sorted({canonical(ref) for ref in refs})
            name = task.known_fields.get("student_name")
            if not subjects or not name or (
                name not in (published.approved_message or "") and name not in published.reply.text
            ):
                name = None
            missing = task.missing_fields or (published.missing_fields if len(plan.tasks) == 1 else [])
            status = ("pending" if missing else "completed" if observed.status == "answered"
                      else "no_evidence" if observed.status == "no_evidence" else "partial")
            if (status == "completed" and len(plan.tasks) == 1 and refs
                    and not published.profile_view and has_unresolved(published.reply.text)):
                status = "partial"
            evidence = [FactRef(kind="user_statement", source="question")]
            if status in {"completed", "partial"} and observed.status != "unavailable":
                analysis = task.intent in {"academic_risk", "career_advice", "rewrite_reply",
                                           "general_qa", "writing_assist", "product_help"}
                if analysis or (status == "completed" and refs and not published.profile_view):
                    source = "preview" if any(ref.startswith("preview-") for ref in refs) else task.target
                    evidence.append(FactRef(kind="agent_analysis" if analysis else "verified_fact",
                                            source=source, version=observed.version, as_of=observed.as_of))
                for i, citation in enumerate(published.reply.citations):
                    if citation in observed.citations:
                        evidence.append(FactRef(kind="verified_fact", source=citation.type,
                                                citation=i, version=citation.version))
            if status != "completed":
                evidence.append(FactRef(kind="unverified_item", source="reply"))
            replace = None
            if plan.context_relation == "correction" and len(plan.tasks) == 1:
                prior = snapshot.last_student_task or snapshot.last_policy
                if prior and task.intent == prior.intent:
                    replace = prior.memory_id
            scope = " ".join(filter(None, (task.known_fields.get("time_range"), task.metric)))
            digest = TaskDigest(
                key=task.memory_id, local_id=task.id, intent=task.intent, status=status, scope=scope or None,
                subjects=subjects, mention=name, missing=missing, evidence=evidence, replaces=replace,
                clarification=updated.pending_clarification if updated and missing else None,
                dependencies=[keys[dep] for dep in task.depends_on if dep in keys],
            )
            resume = _resume(task, observed, subjects) if not batch and observed.status != "unavailable" else None
            deltas.append(TaskDelta(digest=digest, resume=resume))
        return deltas

    @staticmethod
    def anchor(kinds: Sequence[str]) -> int | None:
        # A denial, an outage or a failed query is a barrier. Only deliberate no-op
        # replies can be skipped, and the selected source still requires revalidation.
        return next((i for i in reversed(range(len(kinds))) if kinds[i] not in {"courtesy", "history"}), None)

    @staticmethod
    def task_update(
        snapshot: IntentSnapshot, *, subject_ref: str | None, student_tasks: list[IntentTask],
        waiting: list[IntentTask], choice: IntentChoice | None, last_policy: IntentTask | None,
    ) -> SessionState:
        identities = {(t.known_fields.get("student_name"), t.subject_ref) for t in student_tasks}
        if len(identities) > 1 or any("student_name" in task.missing_fields for task in waiting):
            subject_ref = None
        last = None
        if subject_ref and len(student_tasks) == 1:
            task = student_tasks[0]
            last = task.model_copy(update={
                "known_fields": {k: v for k, v in task.known_fields.items() if k != "student_name"},
                "subject_ref": subject_ref,
            })
        elif subject_ref and not student_tasks and subject_ref == snapshot.subject_ref:
            last = snapshot.last_student_task
        return SessionState(subject_ref=subject_ref, intent_snapshot=IntentSnapshot(
            subject_ref=subject_ref, pending_tasks=waiting, pending_choice=choice,
            last_policy=last_policy, last_student_task=last,
        ))
