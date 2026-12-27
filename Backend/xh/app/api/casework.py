"""Additional development endpoints. No changes to the existing warning response."""
import hmac
import os
from typing import Literal
from threading import RLock

from fastapi import APIRouter, Depends, Request

from app.api.fenghuo_access import AuditedRoute, Reader, ReviewCounselor, begin, grants_for
from app.config import Settings, settings
from app.data.dependencies import academic_source
from app.domain.casework import LEVELS, cases, missing, now, reminder
from app.errors import AppError
from app.schemas.casework import Action, Level, Review, State, Verdict
from app.schemas.fenghuo import ReviewInput
from app.storage.warning_store import WarningStore
from app.domain.academic.indicators import require_quality
from app.api.internal_academic import _projection
from app.integrations.fenghuo import LocalFenghuoAdapter, forget_released

router = APIRouter(prefix="/api/v1/agents/fenghuo", tags=["烽火跟进"], route_class=AuditedRoute)


_repair = {}
_lock = RLock()


def on_review(current, record):
    if record.review and record.warning.triggered is True:
        review = Review(record_id=record.warning.record_id, counselor_id=record.review.counselor_id,
                        outcome=record.review.outcome, reviewed_at=record.reviewed_at)
        args = (review.record_id, record.student_id, record.warning.warning_type, review)
        key = (current.var_dir.resolve(), review.record_id)
        with _lock:
            try:
                cases(current.var_dir).resolve(*args)
            except Exception as exc:
                _repair[key] = args
                raise AppError(503, "TASK_SYNC_PENDING", "复核已保存，建单待补偿，请重试或查询待办") from exc
            _repair.pop(key, None)
    return record


def authorize_source(request, current, producer):
    audit = begin(request, current)
    if current.app_env != "dev":
        missing()
    keys = {name: os.getenv("XH_" + name.upper() + "_TOKEN", "") for name in ("pengcheng", "wendian")}
    secret = keys[producer]
    reserved = [v.get_secret_value() for v in current.fenghuo_access_tokens.values()]
    reserved.append(current.academic_harness_token.get_secret_value())
    if (not secret or secret in reserved or list(keys.values()).count(secret) != 1
            or len(request.headers.getlist("authorization")) != 1
            or not hmac.compare_digest(request.headers["authorization"].encode(), ("Bearer " + secret).encode())):
        raise AppError(401, "INVALID_SOURCE", "来源身份无效")
    audit.actor, audit.role = producer, "service"


@router.post("/decisions")
def receive(body: Verdict, request: Request, current: Settings = Depends(settings)):
    authorize_source(request, current, body.checked_by)
    rid = cases(current.var_dir).receive(body)
    request.state.audit.target = rid
    return dict(record_id=rid, request_id=body.request_id, status=body.status, triggered=body.triggered)


def visible_alerts(current, actor, state=None, kind=None, level=None, sid=None):
    source = academic_source(current, snapshot=True)
    def allowed(student):
        return (not sid or sid == student) and source.is_authorized(actor, student)
    rows = []
    if kind != "employment_risk":
        store = WarningStore(current.var_dir)
        for outcome in ([state] if state else ["pending", "confirmed", "rejected"]):
            before = None
            while True:
                page = store.queue(allowed, outcome, 100, before)
                for row in page["items"]:
                    rows.append(dict(record_id=row["record_id"], student_id=row["student_id"],
                                     term=row["term"], warning_level=row["level"], outcome=row["state"],
                                     warning_type="academic_risk", checked_by="fenghuo",
                                     created_at=row["created_at"], ruleset_version=row["version"]))
                before = page["next_before"]
                if not before:
                    break
    for event in cases(current.var_dir).decisions():
        v, review = event["verdict"], event["review"]
        outcome = review.outcome if review else "pending"
        if (v.triggered and allowed(v.student_id) and (not kind or v.warning_type == kind)
                and (not state or state == outcome)):
            rows.append(dict(record_id=event["record_id"], student_id=v.student_id, term=v.term,
                             warning_level=v.warning_level, outcome=outcome, warning_type=v.warning_type,
                             checked_by=v.checked_by, created_at=event["created_at"], ruleset_version=v.ruleset_version))
    return sorted((r for r in rows if not level or r["warning_level"] == level),
                  key=lambda r: (LEVELS.index(r["warning_level"]), -r["created_at"].timestamp()))


@router.get("/inbox")
def inbox(reader: Reader, state: Literal["pending", "confirmed", "rejected"] | None = None,
          warning_type: Literal["academic_risk", "employment_risk"] | None = None,
          warning_level: Level | None = None, current: Settings = Depends(settings)):
    items = visible_alerts(current, reader.actor, state, warning_type, warning_level)
    tasks_by_record = {t.record_id: t for t in cases(current.var_dir).tasks()}
    for item in items:
        task = tasks_by_record.get(item["record_id"])
        item["task_status"] = task.status if task else None
        item["released"] = bool(task and task.status == "done" and any(
            h.action_code == "release" for h in cases(current.var_dir).history(task.task_id)))
    return {"items": items}


@router.get("/inbox/{record_id}")
def detail(record_id: str, reader: Reader, current: Settings = Depends(settings)):
    source = academic_source(current, snapshot=True)
    for row in cases(current.var_dir).decisions():
        if row["record_id"] == record_id:
            v = row["verdict"]
            if not v.triggered or not source.is_authorized(reader.actor, v.student_id):
                missing()
            return dict(**v.model_dump(exclude={"facts"}), record_id=record_id, created_at=row["created_at"],
                        warning_decision_fact=[dict(record_id=record_id, **f.model_dump()) for f in v.facts],
                        warning_review=row["review"])
    record = WarningStore(current.var_dir).get(record_id)
    if (not record.student_id or record.warning.triggered is not True
            or not source.is_authorized(reader.actor, record.student_id)):
        missing()
    w = record.warning
    review = record.review
    return dict(record_id=record_id, request_id=record.request_id, student_id=record.student_id,
                term=record.term, created_at=record.created_at, ruleset_id=None,
                **w.model_dump(exclude={"rule_decisions","record_id","triggered_rules"}),
                warning_decision_fact=[dict(record_id=record_id, rule_id=d.rule.rule_id,
                    rule_version=d.rule.version, field_code=d.rule.field, comparator=d.rule.operator,
                    threshold_value=d.rule.threshold, actual_value=d.actual_value, decision=d.status,
                    evidence_refs=[d.rule.source_locator] + (["lower_bound"] if d.is_lower_bound else []))
                    for d in w.rule_decisions],
                warning_review=Review(record_id=record_id, counselor_id=review.counselor_id,
                                      outcome=review.outcome, reviewed_at=record.reviewed_at) if review else None)


@router.post("/inbox/{record_id}/review")
def decide(record_id: str, body: ReviewInput, reviewer: ReviewCounselor, current: Settings = Depends(settings)):
    port = cases(current.var_dir)
    for event in port.decisions():
        if event["record_id"] != record_id:
            continue
        v = event["verdict"]
        if not v.triggered or not academic_source(current).is_authorized(reviewer.actor, v.student_id):
            missing()
        if body.note:
            raise AppError(422, "NO_CIPHER", "模拟外部复核不保存明文意见，请仅提交结论")
        review = Review(record_id=record_id, counselor_id=reviewer.actor, outcome=body.outcome, reviewed_at=now())
        task = port.resolve(record_id, v.student_id, v.warning_type, review)
        return dict(record_id=record_id, outcome=body.outcome, task_id=task.task_id if task else None)
    from app.api.fenghuo import review_warning
    record = review_warning(record_id, body, reviewer, current)
    return dict(record_id=record_id, outcome=record.review.outcome,
                task_id=record_id if record.review.outcome == "confirmed" else None)


def visible_tasks(current, actor):
    source = academic_source(current, snapshot=True)
    port, stamp = cases(current.var_dir), now()
    with _lock:
        for key, args in list(_repair.items()):
            if (key[0] == current.var_dir.resolve() and args[3].counselor_id == actor
                    and grants_for(current, actor)[1] and source.is_authorized(actor, args[1])):
                try:
                    port.resolve(*args)
                except Exception as exc:
                    raise AppError(503, "TASK_SYNC_PENDING", "待办同步暂未完成") from exc
                del _repair[key]
    levels = {r["record_id"]: r["warning_level"] for r in visible_alerts(current, actor, "confirmed")}
    items = []
    for t in port.tasks():
        if t.assignee_id != actor or not source.is_authorized(actor, t.student_id):
            continue
        status, deadline = reminder(t, port.history(t.task_id), stamp)
        items.append(dict(**t.model_dump(), reminder=status, effective_due_at=deadline,
                          warning_level=levels.get(t.record_id)))
    return sorted(items, key=lambda r: (r["reminder"] == "closed",
                  LEVELS.index(r["warning_level"]) if r["warning_level"] in LEVELS else 4,
                  r["effective_due_at"].timestamp() if r["effective_due_at"] else float("inf"), r["task_id"]))


@router.get("/tasks")
def tasks(reader: Reader, status: State | None = None, overdue: bool = False,
          reminder_state: Literal["soon", "overdue", "scheduled", "unscheduled", "closed"] | None = None,
          current: Settings = Depends(settings)):
    return {"items": [r for r in visible_tasks(current, reader.actor)
                      if (not status or r["status"] == status) and (not overdue or r["reminder"] == "overdue")
                      and (not reminder_state or r["reminder"] == reminder_state)]}


def owned(current, actor, task_id):
    for t in cases(current.var_dir).tasks():
        if t.task_id == task_id and t.assignee_id == actor and academic_source(current).is_authorized(actor, t.student_id):
            return t
    missing()


def clearance(current, task):
    port = cases(current.var_dir)
    if any(e["record_id"] == task.record_id for e in port.decisions()):
        return port.reassessment(task.record_id)
    saved = WarningStore(current.var_dir).get(task.record_id)
    if not saved.term or saved.student_id != task.student_id or not saved.review or saved.review.outcome != "confirmed":
        return None
    source = academic_source(current, snapshot=True).primary
    if not source.is_available():
        return None
    facts = source.get_facts(task.student_id, saved.term)
    if not facts or facts.missing_fields:
        return None
    require_quality(facts, task.student_id, saved.term)
    rules = LocalFenghuoAdapter(current).active_rules()
    signal = _projection(facts, "risk", saved.term, rules).get("signal")
    if not signal or signal["level"] != "none" or rules.version != saved.warning.ruleset_version:
        return None
    cleared = {r["rule_id"] for r in signal["conditions"] if r["status"] == "miss"}
    if not saved.warning.triggered_rules or not set(saved.warning.triggered_rules) <= cleared:
        return None
    import hashlib
    return "recheck:" + hashlib.sha256(repr((task.record_id, facts.as_of, signal)).encode()).hexdigest()


@router.get("/tasks/{task_id}/reassessment")
def reassess_task(task_id: str, reviewer: ReviewCounselor, current: Settings = Depends(settings)):
    task = owned(current, reviewer.actor, task_id)
    ref = clearance(current, task) if task.status in ("pending", "in_progress") else None
    return dict(task_id=task_id, revision=task.revision, eligible=bool(ref), evidence_ref=ref)


@router.post("/tasks/{task_id}/actions")
def act(task_id: str, body: Action, reviewer: ReviewCounselor, current: Settings = Depends(settings)):
    task = owned(current, reviewer.actor, task_id)
    reviewer.target = task.record_id
    if body.action_code == "release" and clearance(current, task) != body.evidence_ref:
        raise AppError(409, "RECHECK_REQUIRED", "复评未通过或依据已变化")
    if body.assignee_id:
        if body.assignee_id == reviewer.actor:
            raise AppError(409, "SAME_OWNER", "任务已归当前负责人")
        if not grants_for(current, body.assignee_id)[1] or not academic_source(current).is_authorized(
                body.assignee_id, task.student_id):
            missing()
    updated = cases(current.var_dir).apply(task_id, reviewer.actor, body)
    if body.action_code == "release":
        forget_released(current.var_dir, task.student_id, task.record_id)
    return updated


@router.get("/tasks/{task_id}/timeline")
def timeline(task_id: str, reader: Reader, current: Settings = Depends(settings)):
    task = owned(current, reader.actor, task_id)
    record = detail(task.record_id, reader, current)
    events = cases(current.var_dir).transitions(task_id)
    if owned(current, reader.actor, task_id).revision != task.revision:
        raise AppError(409, "STATE_CONFLICT", "任务已变更，请刷新")
    return dict(task=task, warning_created_at=record["created_at"], warning_review=record["warning_review"],
                released=any(e["action_code"] == "release" for e in events), followups=events)
