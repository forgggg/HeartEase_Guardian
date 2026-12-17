from dataclasses import dataclass

from .models import Intent, KnownField, Target


@dataclass(frozen=True)
class IntentSpec:
    target: Target
    label: str
    fields: tuple[KnownField, ...]
    data: tuple[str, ...]
    individual: bool = False


REGISTRY: dict[Intent, IntentSpec] = {
    "student_lookup": IntentSpec(
        "data_engine", "查学生基本信息", ("student_name",),
        ("student_identity", "student_profile"), individual=True,
    ),
    "policy_lookup": IntentSpec(
        "wendian", "查制度或培养方案", ("student_name", "enroll_year", "major", "policy_topic"),
        ("applicable_policy",),
    ),
    "academic_review": IntentSpec(
        "xuehai", "查学业情况", ("student_name", "time_range"),
        ("student_identity", "student_profile", "academic_records", "applicable_policy"), individual=True,
    ),
    "warning_lookup": IntentSpec(
        "fenghuo", "查已有预警", ("student_name", "time_range"),
        ("student_identity", "student_profile", "warning_records"), individual=True,
    ),
    "academic_risk": IntentSpec(
        "fenghuo", "研判学业风险", ("student_name", "risk_type"),
        ("student_identity", "student_profile", "academic_records", "applicable_policy"), individual=True,
    ),
    "career_advice": IntentSpec(
        "pengcheng", "给就业建议", ("student_name",),
        ("student_identity", "student_profile", "alumni_cases", "recruitment_jobs"), individual=True,
    ),
    "todo_lookup": IntentSpec(
        "data_engine", "查我的待办", ("time_range", "todo_status", "todo_type"), ("counselor_todos",),
    ),
    "rewrite_reply": IntentSpec(
        "changfeng", "改写已审核答复", (), ("approved_reply",),
    ),
}
