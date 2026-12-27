"""Read-only academic worklist, with per-request scope verification."""
from datetime import datetime, timezone
from collections import OrderedDict
from hashlib import sha256
from threading import RLock
from copy import deepcopy

from fastapi import APIRouter, Depends
from pydantic import Field

from app.api.fenghuo_access import Reader, AuditedRoute
from app.api.internal_academic import has_term_data, _projection
from app.config import Settings, settings
from app.data.dependencies import academic_source
from app.data.terms import normalize_term, term_key
from app.domain.academic.v1 import AcademicFeed, read_v1, snapshot
from app.domain.academic.indicators import quality_issues
from app.schemas.requests import AcademicTerm
from app.domain.casework import LEVELS, cases, reminder, now
from app.errors import AppError
from app.integrations.fenghuo import LocalFenghuoAdapter
from app.schemas.casework import Contract, Id

router = APIRouter(prefix="/api/v1/agents/academic", tags=["学海帮扶"], route_class=AuditedRoute)


def academic_feed() -> AcademicFeed | None:
    """Inject a field-level provider via app.dependency_overrides once available."""
    return None


class Selection(Contract):
    term: AcademicTerm
    student_ids: list[Id] | None = Field(default=None, min_length=1, max_length=500)
    class_name: str | None = Field(default=None, min_length=1, max_length=100)
    compare_term: AcademicTerm | None = None


def comparison(source, sid, previous, data):
    baseline = source.get_facts(sid, previous)
    if (not has_term_data(baseline) or quality_issues(baseline) or baseline.student["student_id"] != sid
            or normalize_term(baseline.term) != normalize_term(previous)):
        return {"term": previous, "status": "insufficient_data"}
    before = snapshot(baseline)
    def metrics(item):
        credits = item.get("school_credit_progress") or {}
        return ({k: item["academic_term_fact"][k] for k in ("average_score", "gpa")}
                | {k: item[k] for k in ("failed_course_count", "absence_count")}
                | {k: credits.get(k) for k in ("earned_credits", "expected_credits")})
    old, new = metrics(before), metrics(data)
    delta = {k: round(new[k] - old[k], 3) if old[k] is not None and new[k] is not None else None for k in old}
    return {"term": previous, "change": delta, "baseline": old, "current": new,
            "data_as_of": baseline.as_of, "source_refs": baseline.sources}


# Cache derived results only, with fresh authorization, comparison and deadlines outside the cache.
_cache = OrderedDict()
_lock = RLock()


def assess_cached(facts, rules, rule_hash):
    key = (rule_hash, sha256(repr(facts).encode()).digest())
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return deepcopy(_cache[key]), True
        data = snapshot(facts)
        signal = _projection(facts, "risk", facts.term, rules).get("signal") or {}
        data["assessment"] = signal
        data["explanation"] = {
            "average_score": "按课程等权求平均，缺分或重复修读未核实时不计算",
            "course_count": len(facts.current_courses or []),
            "credit_gap": None,
            "thresholds": [c for c in signal.get("conditions", []) if c["status"] == "hit"],
            "source_refs": facts.sources, "data_as_of": facts.as_of,
        }
        credits = facts.credits or {}
        if credits.get("expected_credits") is not None and credits.get("earned_credits") is not None:
            data["explanation"]["credit_gap"] = round(credits["expected_credits"] - credits["earned_credits"], 2)
        actions = []
        if data["support"]:
            actions.append("逐门核对补考、重修资格和现有报名记录")
        if data["absence_count"]:
            actions.append("对照考勤核实请假与缺勤记录" + ("，优先核对未通过课程" if data["support"] else ""))
        if (data["explanation"]["credit_gap"] or 0) > 0:
            actions.append("对照培养方案核实本学期尚缺的学分")
        if facts.missing_fields or signal.get("level") == "unknown":
            actions.append("先补齐缺失资料，再复核风险")
        data["suggestions"] = actions
        _cache[key] = deepcopy(data)
        if len(_cache) > 512:
            _cache.popitem(last=False)
        return data, False


@router.post("/support")
def support(body: Selection, reader: Reader, current: Settings = Depends(settings),
            feed: AcademicFeed | None = Depends(academic_feed)):
    if body.compare_term and (not term_key(body.compare_term)[0] or not term_key(body.term)[0]
                              or term_key(body.compare_term)[:2] >= term_key(body.term)[:2]):
        raise AppError(422, "INVALID_PERIOD", "对比学期须早于当前查询学期")
    source = academic_source(current, snapshot=True)
    if not source.primary.is_available():
        raise AppError(503, "SOURCE_UNAVAILABLE", "当前数据源不可用")
    roster = set(source.primary.student_ids())
    wanted = set(body.student_ids) if body.student_ids else roster
    selected = [s for s in sorted(roster & wanted) if source.is_authorized(reader.actor, s)]
    if body.student_ids and set(selected) != wanted:
        raise AppError(404, "NOT_VISIBLE", "未找到可见学生")
    if len(selected) > 500 and not body.class_name:
        raise AppError(422, "TOO_MANY", "请缩小筛查范围")
    try:
        rules = LocalFenghuoAdapter(current).active_rules()
    except (ValueError, OSError):
        raise AppError(503, "RULES_UNAVAILABLE", "无法核实规则，未执行筛查") from None
    reader.version = rules.version
    rule_hash = sha256(rules.model_dump_json().encode()).digest()
    reused = 0
    selected_set = set(selected)
    rows, deadlines = [], {}
    port = cases(current.var_dir)
    for t in port.tasks():
        if t.assignee_id == reader.actor and t.student_id in selected_set and t.task_type == "academic_risk":
            _, due = reminder(t, port.history(t.task_id), now())
            if due:
                deadlines[t.student_id] = min(deadlines.get(t.student_id, due), due)
    for sid in selected:
        try:
            f = source.primary.get_facts(sid, body.term)
        except (TypeError, ValueError, KeyError, ArithmeticError):
            if not body.class_name:
                rows.append(dict(student_id=sid, status="insufficient_data", warning_level="unknown",
                                 missing_fields=["invalid_academic_data"]))
            continue
        if body.class_name and (not f or f.student.get("class_name") != body.class_name):
            continue
        if len(rows) >= 500:
            raise AppError(422, "TOO_MANY", "请缩小筛查范围")
        if (not has_term_data(f) or f.student.get("student_id") != sid
                or normalize_term(f.term) != normalize_term(body.term)):
            rows.append(dict(student_id=sid, status="insufficient_data", warning_level="unknown"))
            continue
        issues = quality_issues(f)
        if issues:
            rows.append(dict(student_id=sid, status="insufficient_data", warning_level="unknown",
                             missing_fields=issues))
            continue
        data, cached = assess_cached(f, rules, rule_hash)
        reused += int(cached)
        if feed is not None:
            # Keep historical totals separate from term metrics. Do not expose raw enrollment data.
            try:
                packet = read_v1(feed, sid, body.term)
            except (ValueError, TypeError, KeyError):
                rows.append(dict(student_id=sid, status="insufficient_data", warning_level="unknown",
                                 missing_fields=["inconsistent_feed"]))
                reused -= int(cached)
                continue
            data["academic_cumulative_summary"] = packet.get("academic_cumulative_summary", [])
            data["academic_term"] = packet.get("academic_term", [])
        assessment = data["assessment"]
        level = assessment.get("level", "unknown")
        if not assessment.get("conditions"):
            level = "unknown"
        status = "hit" if level in LEVELS else "miss" if level == "none" else "insufficient_data"
        if body.compare_term:
            data["comparison"] = comparison(source.primary, sid, body.compare_term, data)
        rows.append(dict(student_id=sid, status=status, warning_level=level, due_at=deadlines.get(sid), **data))
    rows.sort(key=lambda r: (LEVELS.index(r["warning_level"]) if r["warning_level"] in LEVELS else 4,
                             r.get("due_at") or datetime.max.replace(tzinfo=timezone.utc),
                             -(r.get("failed_course_count") or 0), r["student_id"]))
    return {"items": rows, "source_kind": source.primary.source_kind, "ruleset_version": rules.version,
            "reused": reused, "recomputed": sum("assessment" in row for row in rows) - reused}


class ChangedStudents(Contract):
    term: AcademicTerm
    student_ids: list[Id] = Field(min_length=1, max_length=500)


@router.post("/support/changes")
def reassess(body: ChangedStudents, reader: Reader, current: Settings = Depends(settings),
             feed: AcademicFeed | None = Depends(academic_feed)):
    """Reload named students and reuse unchanged evaluations. Never create alerts on reads."""
    return support(Selection(term=body.term, student_ids=body.student_ids), reader, current, feed)
