from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from app.api.casework import visible_alerts, visible_tasks, detail
from app.api.internal_academic import AccessRequest, require_harness
from app.api.fenghuo_access import begin, grants_for
from app.config import Settings, settings
from app.data.dependencies import academic_source
from app.data.terms import normalize_term
from app.domain.casework import CST, cases, missing, now
from app.errors import AppError


METRICS = {"failed_course_count":"未通过课程数", "absence_count":"缺勤次数",
           "core_failed_course_count":"未通过核心课程数", "late_count":"迟到次数",
           "average_score":"平均分", "gpa":"绩点", "credit_gap":"学分缺口",
           "average_score_change":"均分变化", "earned_credits":"已获学分",
           "credit_completion_rate":"学分完成率", "retake_course_count":"重修门数",
           "remedial_course_count":"补考门数", "expected_credits":"应获学分",
           "previous_average_score":"上一学期均分", "cet4_score":"四级成绩", "cet6_score":"六级成绩"}
GRADES = {"critical":"严重", "high":"高", "medium":"中", "low":"低"}


def explanation(record):
    reasons = []
    for fact in record["warning_decision_fact"]:
        if fact["decision"] != "hit" or fact["actual_value"] is None:
            continue
        label = METRICS.get(fact["field_code"], "指标 " + fact["field_code"])
        lower = "至少" if "lower_bound" in fact["evidence_refs"] else ""
        reasons.append(f"{label}{lower}{fact['actual_value']:g}，触发条件 {fact['comparator']} "
                       f"{fact['threshold_value']:g}（{fact['rule_id']}，版本 {fact['rule_version']}）")
    return "。".join(reasons) or "历史快照缺少可核实的判定依据"


def task_line(row):
    labels = {"done":"已完成", "in_progress":"处理中", "pending":"待完成"}
    states = {"overdue":"已逾期", "soon":"24小时内到期", "scheduled":"已排期",
              "unscheduled":"未设期限", "closed":"已结案"}
    due = row["effective_due_at"]
    date = due.astimezone(CST).strftime("%Y-%m-%d %H:%M") if due else ""
    return (f"{row['title']}（任务尾号 {row['task_id'][-6:]}，学生尾号 {row['student_id'][-3:]}），"
            f"负责人为本人，{labels[row['status']]}，{states[row['reminder']]} {date}").strip()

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
        if not body.time_range:
            term = current.academic_current_term
            if not term:
                raise AppError(503, "UNKNOWN_PERIOD", "暂不能确认当前学期")
        port = cases(current.var_dir)
        linked = {t.record_id: t for t in port.tasks() if t.student_id == sid}
        for row in visible_alerts(current, actor, kind="academic_risk", sid=sid):
            if not term or normalize_term(row["term"] or "") == normalize_term(term):
                label = {"pending": "待复核", "confirmed": "已确认", "rejected": "已驳回"}[row["outcome"]]
                if len(lines) < 10:
                    item = detail(row["record_id"], event, current)
                    reason = explanation(item)
                    task = linked.get(row["record_id"])
                    if task and any(h.action_code == "release" for h in port.history(task.task_id)):
                        label = "复核后已解除，以下是历史触发依据"
                    elif task and task.status == "done":
                        label += "，跟进已结案"
                    elif row["outcome"] == "rejected":
                        label += "，不计为有效预警"
                    level = GRADES.get(row["warning_level"], "待核实")
                    lines.append(f"{row['term']} 学业预警，{label}，记录等级为{level}。{reason}")
                else:
                    lines.append("")
    else:
        if body.time_range not in (None, "今天", "这周", "本周") or body.student_ref:
            raise AppError(503, "UNKNOWN_SCOPE", "暂不支持该查询范围")
        if body.todo_status == "待复核":
            if not can_review:
                missing()
            for row in visible_alerts(current, actor, "pending"):
                if in_window(row["created_at"], body.time_range, today):
                    refs.add("xh:" + row["student_id"])
                    title = "就业预警待复核" if row["warning_type"] == "employment_risk" else "学业预警待复核"
                    lines.append(f"{title}（学生尾号 {row['student_id'][-3:]}，{row['term']}）")
        else:
            for row in visible_tasks(current, actor):
                done = body.todo_status == "已完成"
                if done != (row["status"] == "done") or row["status"] == "cancelled":
                    continue
                if body.todo_status == "快到期" and row["reminder"] != "soon":
                    continue
                stamp = row["completed_at"] if done else row["effective_due_at"] or row["created_at"]
                if in_window(stamp, body.time_range, today) or (
                        body.time_range == "今天" and row["reminder"] == "overdue"):
                    refs.add("xh:" + row["student_id"])
                    lines.append(task_line(row))
    text = f"联调范围内共 {len(lines)} 条。" + ("仅展示前 10 条。" if len(lines) > 10 else "") + "。".join(lines[:10])
    if not lines and body.intent == "warning_lookup":
        text += "未查到已触发记录。风险试算不会写入预警，仍需核查当期学业资料。"
    event.record("ok")
    return dict(request_id=body.request_id, counselor_id=actor, text=text, subject_refs=sorted(refs))
