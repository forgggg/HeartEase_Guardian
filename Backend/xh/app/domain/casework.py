"""Single-process development implementation. Replace via the CasePort boundary."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Protocol
from uuid import uuid4
from app.data.terms import normalize_term

from app.errors import AppError
from app.schemas.casework import Action, Followup, Review, Verdict, WorkTask

CST = timezone(timedelta(hours=8))
LEVELS = ("critical", "high", "medium", "low")


def now():
    return datetime.now(timezone.utc)


def conflict():
    raise AppError(409, "STATE_CONFLICT", "记录已变化，请刷新后再操作")


def missing():
    raise AppError(404, "NOT_VISIBLE", "未找到可见记录")


class CasePort(Protocol):
    """Implement review + task and revision + followup as atomic pairs."""
    def receive(self, verdict: Verdict) -> str: ...
    def decisions(self) -> list[dict]: ...
    def resolve(self, record_id: str, student_id: str, kind: str, review: Review) -> WorkTask | None: ...
    def tasks(self) -> list[WorkTask]: ...
    def history(self, task_id: str) -> list[Followup]: ...
    def apply(self, task_id: str, actor: str, action: Action) -> WorkTask: ...
    def reassessment(self, record_id: str) -> str | None: ...
    def transitions(self, task_id: str) -> list[dict]: ...


class MemoryCases:
    def __init__(self):
        self.lock = RLock()
        self._events = {}
        self._latest = {}
        self._by_request = {}
        self._reviews = {}
        self._tasks = {}
        self._history = {}
        self._transitions = {}
        self._sequence = 0

    def receive(self, verdict):
        key = (verdict.checked_by, verdict.request_id, verdict.student_id, verdict.warning_type)
        scope = (verdict.checked_by, verdict.student_id, normalize_term(verdict.term),
                 verdict.warning_type, verdict.ruleset_id)
        def identity(v):
            facts = sorted((f.rule_id, f.rule_version, f.field_code, f.comparator, f.threshold_value,
                            f.actual_value, f.decision, tuple(sorted(f.evidence_refs))) for f in v.facts)
            return v.ruleset_version, v.status, v.warning_level, facts
        with self.lock:
            if key in self._by_request:
                rid, original = self._by_request[key]
                if original != verdict:
                    conflict()
                return rid
            last = self._latest.get(scope)
            if last and identity(self._events[last][0]) == identity(verdict):
                self._by_request[key] = (last, verdict)
                return last
            rid = uuid4().hex
            self._events[rid] = (verdict, now())
            self._by_request[key] = (rid, verdict)
            self._latest[scope] = rid
            return rid

    def reassessment(self, record_id):
        with self.lock:
            if record_id not in self._events:
                return None
            old = self._events[record_id][0]
            latest = self._latest[(old.checked_by, old.student_id, normalize_term(old.term),
                                   old.warning_type, old.ruleset_id)]
            result = self._events[latest][0]
            if result.status != "miss" or result.ruleset_version != old.ruleset_version:
                return None
            def rule(f):
                return f.rule_id, f.rule_version, f.field_code, f.comparator, f.threshold_value
            cleared = {rule(f) for f in result.facts if f.decision == "miss" and f.evidence_refs}
            return latest if all(rule(f) in cleared for f in old.facts if f.decision == "hit") else None

    def decisions(self):
        with self.lock:
            return [dict(record_id=rid, verdict=v, created_at=stamp, review=self._reviews.get(rid))
                    for rid, (v, stamp) in self._events.items()]

    def resolve(self, record_id, student_id, kind, review):
        with self.lock:
            if record_id in self._reviews:
                prev = self._reviews[record_id]
                if (prev.counselor_id, prev.outcome) != (review.counselor_id, review.outcome):
                    conflict()
                return self._tasks.get(record_id)
            if record_id in self._events:
                event = self._events[record_id][0]
                if not event.triggered or (event.student_id, event.warning_type) != (student_id, kind):
                    conflict()
            task = None
            if review.outcome == "confirmed":
                task = WorkTask(task_id=record_id, student_id=student_id, record_id=record_id,
                                assignee_id=review.counselor_id, source_ref="warning:" + record_id,
                                task_type=kind, title="就业预警跟进" if kind == "employment_risk" else "学业预警跟进",
                                created_at=review.reviewed_at)
                self._tasks[record_id] = task
                self._history[record_id] = []
            self._reviews[record_id] = review
            return task

    def tasks(self):
        with self.lock:
            return list(self._tasks.values())

    def history(self, task_id):
        with self.lock:
            return list(self._history[task_id])

    def apply(self, task_id, actor, action):
        with self.lock:
            t = self._tasks.get(task_id)
            if not t or t.assignee_id != actor:
                missing()
            if t.revision != action.revision or t.status in ("done", "cancelled"):
                conflict()
            change = dict(revision=t.revision + 1)
            code, stamp = action.action_code, now()
            if code == "assign":
                change.update(assignee_id=action.assignee_id, status="pending")
            elif code == "schedule":
                change.update(due_at=action.due_at)
            elif code in ("complete", "cancel", "release"):
                if code == "release" and task_id in self._events and self.reassessment(task_id) != action.evidence_ref:
                    conflict()
                change.update(status="cancelled" if code == "cancel" else "done",
                              completed_at=None if code == "cancel" else stamp)
            else:
                if code == "claim" and t.status != "pending":
                    conflict()
                change.update(status="in_progress")
            updated = t.model_copy(update=change)
            self._sequence += 1
            self._history[task_id].append(Followup(
                followup_id=self._sequence, task_id=task_id, actor_id=actor, occurred_at=stamp,
                action_code=code, next_due_at=action.due_at if code == "schedule" else action.next_due_at,
                outcome_code=action.outcome_code,
                evidence_ref=action.evidence_ref))
            self._tasks[task_id] = updated
            self._transitions[self._sequence] = dict(previous_status=t.status, status=updated.status,
                previous_assignee=t.assignee_id, assignee_id=updated.assignee_id,
                previous_due_at=t.due_at, due_at=updated.due_at, revision=updated.revision)
            return updated

    def transitions(self, task_id):
        with self.lock:
            return [dict(**h.model_dump(), **self._transitions[h.followup_id]) for h in self._history[task_id]]


_ports: dict[Path, CasePort] = {}
_port_lock = RLock()


def register_cases(directory: Path, port: CasePort) -> None:
    """Register a durable implementation at startup, before accepting requests."""
    with _port_lock:
        _ports[directory.resolve()] = port


def cases(directory: Path) -> CasePort:
    key = directory.resolve()
    with _port_lock:
        if key not in _ports:
            _ports[key] = MemoryCases()
        return _ports[key]


def reminder(task, history, stamp):
    if task.status in ("done", "cancelled"):
        return "closed", None
    visit = next((h.next_due_at for h in reversed(history)
                  if h.action_code in ("talk", "follow_up")), None)
    due = min((dt for dt in (task.due_at, visit) if dt), default=None)
    if not due:
        return "unscheduled", None
    if due < stamp:
        return "overdue", due
    return ("soon" if due <= stamp + timedelta(days=1) else "scheduled"), due
