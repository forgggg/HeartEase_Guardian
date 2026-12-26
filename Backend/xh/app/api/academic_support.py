"""Read-only academic worklist, with per-request scope verification."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from pydantic import Field

from app.api.fenghuo_access import Reader, AuditedRoute
from app.api.internal_academic import has_term_data, _projection
from app.config import Settings, settings
from app.data.dependencies import academic_source
from app.data.terms import normalize_term, term_key
from app.domain.academic.v1 import AcademicFeed, read_v1, snapshot
from app.domain.casework import LEVELS, cases, reminder, now
from app.errors import AppError
from app.integrations.fenghuo import LocalFenghuoAdapter
from app.schemas.casework import Contract, Id

router = APIRouter(prefix="/api/v1/agents/academic", tags=["学海帮扶"], route_class=AuditedRoute)


def academic_feed() -> AcademicFeed | None:
    """Inject a field-level provider via app.dependency_overrides once available."""
    return None


class Selection(Contract):
    term: Id = Field(max_length=32)
    student_ids: list[Id] | None = Field(default=None, min_length=1, max_length=500)
    class_name: str | None = Field(default=None, min_length=1, max_length=100)
    compare_term: Id | None = Field(default=None, max_length=32)


def comparison(source, sid, previous, data):
    baseline = source.get_facts(sid, previous)
    if (not has_term_data(baseline) or baseline.student["student_id"] != sid
            or normalize_term(baseline.term) != normalize_term(previous)):
        return {"term": previous, "status": "insufficient_data"}
    before = snapshot(baseline)
    def metrics(item):
        return {k: item["academic_term_fact"][k] for k in ("average_score", "gpa")} | {
            k: item[k] for k in ("failed_course_count", "absence_count")}
    old, new = metrics(before), metrics(data)
    delta = {k: round(new[k] - old[k], 3) if old[k] is not None and new[k] is not None else None for k in old}
    return {"term": previous, "change": delta, "data_as_of": baseline.as_of}


@router.post("/support")
def support(body: Selection, reader: Reader, current: Settings = Depends(settings),
            feed: AcademicFeed | None = Depends(academic_feed)):
    if body.compare_term and (not term_key(body.compare_term)[0] or not term_key(body.term)[0]
                              or term_key(body.compare_term)[:2] >= term_key(body.term)[:2]):
        raise AppError(422, "INVALID_PERIOD", "对比学期须早于当前查询学期")
    source = academic_source(current, snapshot=True)
    if not source.primary.is_available():
        raise AppError(503, "SOURCE_UNAVAILABLE", "当前数据源不可用")
    roster = source.primary.student_ids()
    wanted = set(body.student_ids or roster)
    selected = [s for s in roster if s in wanted and source.is_authorized(reader.actor, s)]
    if body.student_ids and set(selected) != wanted:
        raise AppError(404, "NOT_VISIBLE", "未找到可见学生")
    if len(selected) > 500:
        raise AppError(422, "TOO_MANY", "请缩小筛查范围")
    try:
        rules = LocalFenghuoAdapter(current).active_rules()
    except (ValueError, OSError):
        raise AppError(503, "RULES_UNAVAILABLE", "无法核实规则，未执行筛查") from None
    reader.version = rules.version
    rows, deadlines = [], {}
    port = cases(current.var_dir)
    for t in port.tasks():
        if t.assignee_id == reader.actor and t.student_id in selected and t.task_type == "academic_risk":
            _, due = reminder(t, port.history(t.task_id), now())
            if due:
                deadlines[t.student_id] = min(deadlines.get(t.student_id, due), due)
    for sid in selected:
        f = source.primary.get_facts(sid, body.term)
        if body.class_name and (not f or f.student.get("class_name") != body.class_name):
            continue
        if (not has_term_data(f) or f.student.get("student_id") != sid
                or normalize_term(f.term) != normalize_term(body.term)):
            rows.append(dict(student_id=sid, status="insufficient_data", warning_level="unknown"))
            continue
        data = snapshot(f)
        if feed is not None:
            # Keep historical totals separate from term metrics. Do not expose raw enrollment data.
            packet = read_v1(feed, sid, body.term)
            data["academic_cumulative_summary"] = packet.get("academic_cumulative_summary", [])
            data["academic_term"] = packet.get("academic_term", [])
        assessment = _projection(f, "risk", body.term, rules).get("signal") or {}
        level = assessment.get("level", "unknown")
        status = "hit" if level in LEVELS else "miss" if level == "none" else "insufficient_data"
        if body.compare_term:
            data["comparison"] = comparison(source.primary, sid, body.compare_term, data)
        rows.append(dict(student_id=sid, status=status, warning_level=level, due_at=deadlines.get(sid),
                         assessment=assessment, **data))
    rows.sort(key=lambda r: (LEVELS.index(r["warning_level"]) if r["warning_level"] in LEVELS else 4,
                             r.get("due_at") or datetime.max.replace(tzinfo=timezone.utc),
                             -(r.get("failed_course_count") or 0), r["student_id"]))
    return {"items": rows, "source_kind": source.primary.source_kind, "ruleset_version": rules.version}


class ChangedStudents(Contract):
    term: Id = Field(max_length=32)
    student_ids: list[Id] = Field(min_length=1, max_length=500)


@router.post("/support/changes")
def reassess(body: ChangedStudents, reader: Reader, current: Settings = Depends(settings),
             feed: AcademicFeed | None = Depends(academic_feed)):
    """Explicit change notification. Always reload changed students, without generating alerts on reads."""
    return support(Selection(term=body.term, student_ids=body.student_ids), reader, current, feed)
