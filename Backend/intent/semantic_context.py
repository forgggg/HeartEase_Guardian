"""Derive the bounded semantic view of one revalidated short-term snapshot."""
from .models import (
    Clarification,
    IntentRequest,
    IntentSnapshot,
    IntentTask,
    ModelContext,
    PendingClarification,
    SemanticContext,
)


def describe_question(question: Clarification, tasks: list[IntentTask]) -> PendingClarification | None:
    if question.pending:
        return question.pending
    if question.choice:
        return PendingClarification(
            kind="single_choice", options=tuple(question.choice.options), missing_fields=("intent",),
        )
    waiting = [t for t in tasks if t.missing_fields]
    if not waiting or not question.missing_fields:
        return None
    task = waiting[0] if len(waiting) == 1 else None
    query = task.query if task else None
    return PendingClarification(
        kind="open", topic=task.intent if task else None,
        scope=query.scope if query else None, confirmed_fields=query.requested_fields if query else (),
        missing_fields=tuple(dict.fromkeys(question.missing_fields)),
    )


def pending_question(snapshot: IntentSnapshot) -> PendingClarification | None:
    if snapshot.pending_clarification:
        return snapshot.pending_clarification
    # V1 sessions can have an intent choice or missing slots, never a yes/no proposal.
    if snapshot.pending_choice or snapshot.pending_tasks:
        fields = [key for task in snapshot.pending_tasks for key in task.missing_fields]
        return describe_question(Clarification(
            question="待补充", missing_fields=fields, choice=snapshot.pending_choice,
        ), snapshot.pending_tasks)
    return None


def model_context(request: IntentRequest, *, prior: set[str] | None = None) -> ModelContext:
    snapshot = request.session_snapshot
    flags: ModelContext = {
        "has_subject": len(prior) == 1 if prior else bool(snapshot.subject_ref),
        "has_approved_reply": bool(snapshot.reply_message_id),
    }
    # An in-turn subject must never inherit a previous turn's topic or scope.
    if prior:
        return flags
    pending = pending_question(snapshot)
    active = snapshot.active_task
    listed = request.roster_context == "listed"
    view = None
    if pending:
        view = SemanticContext(
            active_topic=pending.topic, previous_scope=pending.scope,
            previous_fields=pending.confirmed_fields, task_status="awaiting_clarification",
            has_pending_task=True, pending_fields=pending.missing_fields,
            clarification_type=pending.kind, clarification_options=pending.options,
        )
    elif listed or active:
        query = active.query if active else None
        if listed and (not query or query.operation != "list"):
            # Legacy, revalidated group. Do not guess the fields it displayed.
            view = SemanticContext(active_topic="student_lookup", previous_operation="list",
                                   has_verified_previous_group=True, task_status="completed")
        elif active and (listed or query.operation != "list"):
            view = SemanticContext(
                active_topic=active.topic, previous_operation=query.operation,
                previous_scope=query.scope, previous_fields=query.requested_fields,
                task_status=active.status, has_verified_previous_group=listed,
            )
    if view:
        flags["semantic"] = view.model_dump(mode="json", exclude_none=True)
    return flags
