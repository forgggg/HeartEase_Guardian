"""Read one metric from the application schema, without exposing a public query API."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from ..common.identity import Principal
from .mysql import DataSource, read_only

Metric = Literal["average_score", "gpa", "earned_credits"]
_COLUMNS = {"average_score": "f.average_score", "gpa": "f.gpa", "earned_credits": "f.earned_credits"}


@dataclass(frozen=True, repr=False)
class AcademicMetric:
    metric: Metric
    term: str
    value: Decimal | None
    data_as_of: date


def read_metric(database: DataSource, principal: Principal, student_id: str,
                term: str, metric: Metric) -> AcademicMetric | None:
    """Requires a server-resolved principal and an explicit, currently authorized scope.

    All eligibility checks and the fact read share a statement snapshot. An empty
    authorized result is distinct from a refusal or a failed connection.
    """
    if not principal.student_scope or not principal.allows_student(student_id):
        raise PermissionError("当前身份不可见")
    if metric not in _COLUMNS or not term:
        raise ValueError("需指定已支持的学业指标和学期")
    sql = f"""
        SELECT {_COLUMNS[metric]}, f.data_as_of
          FROM (
            SELECT DISTINCT s.student_id
              FROM student_access_scope s
              JOIN app_actor a ON a.actor_id=s.actor_id AND a.enabled=1 AND a.actor_kind='staff'
              JOIN actor_role r ON r.actor_id=a.actor_id
              JOIN access_policy p ON p.role_id=r.role_id AND p.resource_code=s.resource_code
             WHERE s.actor_id=%s AND s.student_id=%s AND s.resource_code='academic.summary'
               AND p.operation='select' AND s.revoked_at IS NULL
               AND s.valid_from<=UTC_TIMESTAMP(3) + INTERVAL 8 HOUR
               AND (s.valid_until IS NULL OR s.valid_until>UTC_TIMESTAMP(3) + INTERVAL 8 HOUR)
          ) permitted
          LEFT JOIN academic_term_fact f ON f.student_id=permitted.student_id AND f.term=%s
    """
    with read_only(database) as cursor:
        cursor.execute(sql, (principal.actor_id, student_id, term))
        row = cursor.fetchone()
    if row is None:
        raise PermissionError("当前授权已失效或不可见")
    if row[1] is None:
        return None
    return AcademicMetric(metric, term, row[0], row[1])
