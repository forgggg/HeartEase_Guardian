"""固定口径的学期统计。引擎、数据版本和身份由后端提供，不从请求体读取。"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from time import monotonic
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import bindparam, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

log = logging.getLogger(__name__)
BEIJING = timezone(timedelta(hours=8))
Term = Annotated[str, Field(pattern=r"^[0-9]{4}-[12]$")]


@dataclass(frozen=True)
class Context:
    actor_id: str
    request_id: str
    allowed_metrics: frozenset[str]


@dataclass(frozen=True)
class Publication:
    """与查询连接所指向的已发布数据配套使用。日期是数据截止日，不控制权限时间。"""
    source_type: Literal["mock", "school"]
    data_version: str
    as_of: date
    min_students: int
    warning_ruleset: tuple[str, str] | None = None

    def __post_init__(self):
        if (self.source_type not in ("mock", "school") or not self.data_version.strip()
                or type(self.min_students) is not int or self.min_students < 2):
            raise ValueError("须明确来源、数据版本和最小分组人数")


@dataclass(frozen=True)
class Metric:
    unit: str
    rows: str
    version: str = "1"


# 每个分支产出 term、student_id、measure。先把明细整理到正确的统计单位。
_COURSES = """
    SELECT r.term, r.student_id, r.{column} AS measure
    FROM school_course_result r JOIN permitted p ON p.student_id = r.student_id
    WHERE r.term IN :terms AND r.data_as_of <= :cutoff
"""
METRICS = {
    "course_pass_rate": Metric("%", _COURSES.format(column="passed")),
    "course_mean_score": Metric("分", _COURSES.format(column="score")),
    "attendance_coverage": Metric("%", """
        SELECT f.term, f.student_id, CASE WHEN EXISTS (
            SELECT 1 FROM school_attendance a
            WHERE a.student_id = f.student_id AND a.term = f.term
        ) THEN 1 ELSE 0 END AS measure
        FROM academic_term_fact f JOIN permitted p ON p.student_id = f.student_id
        WHERE f.term IN :terms AND f.data_as_of <= :cutoff
    """),
    "academic_warning_rate": Metric("%", """
        SELECT w.term, w.student_id,
            MAX(CASE WHEN w.status = 'hit' THEN 1 WHEN w.status = 'miss' THEN 0 END) AS measure
        FROM warning_record w JOIN permitted p ON p.student_id = w.student_id
        WHERE w.term IN :terms AND w.created_at < :tomorrow
          AND w.warning_type = 'academic_risk'
          AND w.ruleset_id = :ruleset AND w.ruleset_version = :revision
        GROUP BY w.term, w.student_id
    """),
}


class AggregateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric_id: str
    terms: tuple[Term, ...] = Field(min_length=1, max_length=12)

    @field_validator("metric_id")
    @classmethod
    def registered(cls, value: str) -> str:
        if value not in METRICS:
            raise ValueError("未登记的指标")
        return value


# 一个语句同时判断授权并聚合。重复角色、交叠授权窗口不能放大事实行数。
_SQL = """
WITH permitted AS (
    SELECT DISTINCT s.student_id
    FROM app_actor a
    JOIN actor_role ar ON ar.actor_id = a.actor_id
    JOIN access_policy policy ON policy.role_id = ar.role_id
    JOIN student_access_scope s
      ON s.actor_id = a.actor_id AND s.resource_code = policy.resource_code
    WHERE a.actor_id = :actor AND a.enabled = 1
      AND policy.resource_code = :resource AND policy.operation = 'select'
      AND s.revoked_at IS NULL AND s.valid_from <= :now
      AND (s.valid_until IS NULL OR s.valid_until > :now)
), facts AS (
    {rows}
), totals AS (
    SELECT term, SUM(measure) AS numerator, COUNT(measure) AS denominator,
           COUNT(*) - COUNT(measure) AS unknown_count,
           COUNT(DISTINCT student_id) AS participants,
           COUNT(DISTINCT CASE WHEN measure IS NOT NULL THEN student_id END) AS known_students
    FROM facts GROUP BY term
)
SELECT gate.can_read, totals.*
FROM (SELECT EXISTS(SELECT 1 FROM permitted) AS can_read) gate
LEFT JOIN totals ON 1 = 1 ORDER BY totals.term
"""
_QUERIES = {
    key: text(_SQL.format(rows=m.rows)).bindparams(bindparam("terms", expanding=True))
    for key, m in METRICS.items()
}


def _group(row, metric: Metric, minimum: int) -> dict:
    dims = {"term": row["term"]}
    # 分母按课次或学生计量，保护阈值始终按不同学生人数计算。
    if row["participants"] < minimum or 0 < row["known_students"] < minimum:
        return {"dimensions": dims, "status": "suppressed"}
    denominator = int(row["denominator"])
    numerator = value = None
    if denominator:
        total = Decimal(str(row["numerator"])).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        numerator = int(total) if metric.unit == "%" else float(total)
        multiplier = 100 if metric.unit == "%" else 1
        value = float((total * multiplier / denominator).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    return {
        "dimensions": dims, "status": "ok" if denominator else "unknown",
        "value": value, "numerator": numerator, "denominator": denominator,
        "unknown_count": int(row["unknown_count"]),
    }


def aggregate(engine: Engine, request: dict, context: Context, publication: Publication) -> dict:
    """只读服务入口。失败不回退到 Mock，不返回数据库异常或学生明细。"""
    start = monotonic()
    metric_id, status = "-", "invalid_request"
    try:
        req = AggregateRequest.model_validate(request)
        metric_id = req.metric_id
        if not context.actor_id or metric_id not in context.allowed_metrics:
            status = "denied"
            return {"status": status}
        metric = METRICS[metric_id]
        params = {
            "resource": f"analytics.{metric_id}", "actor": context.actor_id,
            "terms": sorted(set(req.terms)), "cutoff": publication.as_of,
            "now": datetime.now(BEIJING).replace(tzinfo=None),
        }
        if metric_id == "academic_warning_rate":
            if not publication.warning_ruleset:
                status = "unavailable"
                return {"status": status}
            params["ruleset"], params["revision"] = publication.warning_ruleset
            params["tomorrow"] = publication.as_of + timedelta(days=1)
        with engine.connect() as conn:
            rows = conn.execute(_QUERIES[metric_id], params).mappings().all()
        if not rows[0]["can_read"]:
            status = "denied"
            return {"status": status}
        groups = [_group(r, metric, publication.min_students) for r in rows if r["term"] is not None]
        status = "ok"
        result = {
            "status": status, "metric_id": metric_id, "metric_version": metric.version,
            "as_of": publication.as_of.isoformat(), "data_version": publication.data_version,
            "source_type": publication.source_type, "unit": metric.unit, "groups": groups,
            "empty_terms": sorted(set(req.terms) - {r["term"] for r in rows}),
        }
        if metric_id == "academic_warning_rate":
            result["warning_ruleset"] = publication.warning_ruleset
        return result
    except ValidationError:
        return {"status": "invalid_request"}
    except SQLAlchemyError:
        status = "unavailable"
        return {"status": status}
    finally:
        log.info("aggregate request=%s actor=%s metric=%s version=%s status=%s duration_ms=%.1f",
                 context.request_id, context.actor_id, metric_id, publication.data_version,
                 status, (monotonic() - start) * 1000)
