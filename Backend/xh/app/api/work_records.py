from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from app.api.casework import visible_alerts, visible_tasks
from app.api.internal_academic import AccessRequest, require_harness
from app.api.fenghuo_access import begin, grants_for
from app.config import Settings, settings
from app.data.dependencies import academic_source
from app.data.terms import normalize_term
from app.domain.casework import CST, missing, now
from app.errors import AppError

router = APIRouter(prefix="/internal/v1/academic", dependencies=[Depends(require_harness)],
                   include_in_schema=False)


class RecordQuery(AccessRequest):
    intent: Literal["warning_lookup", "todo_lookup"]
    student_ref: str | None = None
    time_range: str | None = None
    todo_status: Literal["待复核", "快到期", "已完成", "待完成"] | None = None


def in_window(stamp, period, today):
    if not period:
        return True
    if not stamp:
        return False
    day = stamp.astimezone(CST).date()
    if period == "今天":
        return day == today
    if period in ("本周", "这周"):
        return day - timedelta(days=day.weekday()) == today - timedelta(days=today.weekday())
    return False


@router.post("/work-records")
def records(body: RecordQuery, request: Request, response: Response, current: Settings = Depends(settings)):
    response.headers["Cache-Control"] = "private, no-store"
    actor = body.counselor_id
    event = begin(request, current)
    event.actor, event.role = actor, "service"
    role, can_review = grants_for(current, actor)
    if role != "counselor":
        missing()
    refs, lines = set(), []
    today = now().astimezone(CST).date()
    if body.intent == "warning_lookup":
        if not body.student_ref:
            missing()
        source = academic_source(current, snapshot=True)
        ids = {s.student_id for s in source.resolve_student(body.student_ref).candidates
               if source.is_authorized(actor, s.student_id)}
        if len(ids) != 1:
            missing()
        sid = ids.pop()
        refs.add("xh:" + sid)
        term = {"本学期": current.academic_current_term, "上学期": current.academic_previous_term}.get(body.time_range)
        if body.time_range and not term:
            raise AppError(503, "UNKNOWN_PERIOD", "暂不能确认学期")
        for row in visible_alerts(current, actor, kind="academic_risk", sid=sid):
            if not term or normalize_term(row["term"] or "") == normalize_term(term):
                label = {"pending": "待复核", "confirmed": "已确认", "rejected": "已驳回"}[row["outcome"]]
                lines.append(f"{row['term']} 学业预警，{label}")
    else:
        if body.time_range not in (None, "今天", "这周", "本周") or body.student_ref:
            raise AppError(503, "UNKNOWN_SCOPE", "暂不支持该查询范围")
        if body.todo_status == "待复核":
            if not can_review:
                missing()
            for row in visible_alerts(current, actor, "pending"):
                if in_window(row["created_at"], body.time_range, today):
                    refs.add("xh:" + row["student_id"])
                    lines.append("就业预警待复核" if row["warning_type"] == "employment_risk" else "学业预警待复核")
        else:
            for row in visible_tasks(current, actor):
                done = body.todo_status == "已完成"
                if done != (row["status"] == "done") or row["status"] == "cancelled":
                    continue
                if body.todo_status == "快到期" and row["reminder"] != "soon":
                    continue
                stamp = row["completed_at"] if done else row["effective_due_at"] or row["created_at"]
                if in_window(stamp, body.time_range, today):
                    refs.add("xh:" + row["student_id"])
                    lines.append(row["title"] + ("，已完成" if done else "，待完成"))
    text = f"联调范围内共 {len(lines)} 条。" + "。".join(lines[:10])
    event.record("ok")
    return dict(request_id=body.request_id, counselor_id=actor, text=text, subject_refs=sorted(refs))
