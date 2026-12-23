from dataclasses import dataclass

from ..campus_queries import ProfileView
from .models import (
    Intent,
    KnownField,
    Operation,
    OutputField,
    QueryScope,
    QuerySpec,
    Target,
)


@dataclass(frozen=True)
class ReadSpec:
    """An exact field combination supported by an existing executor."""
    operation: Operation
    scopes: tuple[QueryScope, ...]
    outputs: tuple[OutputField, ...]
    view: ProfileView | None = None
    model_allowed: bool = True
    permission: str | None = None
    v2_candidate: bool = False

    def suggestible(self, semantic: bool) -> bool:
        """Suggestion only. This never grants the permission required for delivery."""
        return self.model_allowed or (semantic and self.v2_candidate)

    def matches(self, query: QuerySpec) -> bool:
        return (query.operation == self.operation and query.scope in self.scopes
                and set(query.requested_fields) == set(self.outputs))


PERSON: tuple[QueryScope, ...] = ("named_student", "current_student", "unspecified")
GROUP: tuple[QueryScope, ...] = ("my_students", "previous_group")
DIRECTORY_EXCLUSIONS: tuple[OutputField, ...] = ("phone", "email", "student_id")
METRICS: dict[str, OutputField] = {
    "平均分": "average_score", "绩点": "gpa", "已获学分": "earned_credits", "缺勤次数": "absences",
}


def _contact_reads(operation: Operation, scopes: tuple[QueryScope, ...]) -> tuple[ReadSpec, ...]:
    # Only the standalone group validator can prove the complete field projection.
    return tuple(
        ReadSpec(operation, scopes, fields, view, model_allowed=False,
                 permission="contact.read", v2_candidate=operation == "list")
        for fields, view in ((("phone",), "phone"), (("email",), "email"), (("phone", "email"), "contacts"))
    )


@dataclass(frozen=True)
class IntentSpec:
    target: Target
    label: str
    fields: tuple[KnownField, ...]
    data: tuple[str, ...]
    individual: bool = False
    reads: tuple[ReadSpec, ...] = ()

    def resolve(self, query: QuerySpec, *, from_model: bool = False, semantic: bool = False) -> ReadSpec:
        for read in self.reads:
            if read.matches(query) and (not from_model or read.suggestible(semantic)):
                return read
        raise ValueError("操作、范围或字段组合不属于已登记能力")


REGISTRY: dict[Intent, IntentSpec] = {
    "student_lookup": IntentSpec(
        "data_engine", "查学生基本信息", ("student_name",),
        ("student_identity", "student_profile"), individual=True,
        reads=(
            ReadSpec("query", PERSON, ("class_name", "major")),
            ReadSpec("query", PERSON, ("class_name",)),
            ReadSpec("query", PERSON, ("major",)),
            ReadSpec("query", PERSON, ("profile",), "profile", False),
            ReadSpec("query", PERSON, ("student_id",), "student_id"),
            *_contact_reads("query", PERSON),
            ReadSpec("list", ("my_students",), ("student_name", "class_name"), "roster"),
            ReadSpec("list", ("my_students",), ("student_name",), "roster_names"),
            ReadSpec("list", GROUP, ("student_id",), "student_id"),
            *_contact_reads("list", GROUP),
            # The directory view checks contact.read separately at delivery.
            ReadSpec("list", GROUP, ("student_name", "class_name", "student_id", "phone", "email"),
                     "directory", False),
        ),
    ),
    "policy_lookup": IntentSpec(
        "wendian", "查制度或培养方案", ("student_name", "enroll_year", "major", "policy_topic"),
        ("applicable_policy",),
        reads=(ReadSpec("query", PERSON, ("policy",)),),
    ),
    "academic_review": IntentSpec(
        "xuehai", "查学业情况", ("student_name", "time_range"),
        ("student_identity", "student_profile", "academic_records", "applicable_policy"), individual=True,
        reads=(ReadSpec("query", PERSON, ("academic_record",)),
               ReadSpec("query", PERSON, ("graduation_gap",), model_allowed=False),
               *(ReadSpec("query", PERSON, (metric,)) for metric in METRICS.values())),
    ),
    "warning_lookup": IntentSpec(
        "fenghuo", "查已有预警", ("student_name", "time_range"),
        ("student_identity", "student_profile", "warning_records"), individual=True,
        reads=(ReadSpec("query", PERSON, ("warnings",)),),
    ),
    "academic_risk": IntentSpec(
        "fenghuo", "研判学业风险", ("student_name", "risk_type", "time_range"),
        ("student_identity", "student_profile", "academic_records", "applicable_policy"), individual=True,
        reads=(ReadSpec("assess", PERSON, ("risk",)),
               ReadSpec("assess", ("my_students",), ("risk",), model_allowed=False, permission="risk.screen")),
    ),
    "career_advice": IntentSpec(
        "pengcheng", "给就业建议", ("student_name",),
        ("student_identity", "student_profile", "alumni_cases", "recruitment_jobs"), individual=True,
        reads=(ReadSpec("recommend", PERSON, ("recommendations",)),),
    ),
    "todo_lookup": IntentSpec(
        "data_engine", "查我的待办", ("time_range", "todo_status", "todo_type"), ("counselor_todos",),
        reads=(ReadSpec("query", ("current_user",), ("todos",)),),
    ),
    "small_talk": IntentSpec("changfeng", "日常交流", (), ()),
    "product_help": IntentSpec("changfeng", "产品咨询", (), ()),
    "general_qa": IntentSpec("changfeng", "通用问答", (), ()),
    "writing_assist": IntentSpec("changfeng", "辅助创作", (), ()),
    "unclear": IntentSpec("changfeng", "意图不明确", (), ()),
    "rewrite_reply": IntentSpec(
        "changfeng", "改写已审核答复", (), ("approved_reply",),
        reads=(ReadSpec("rewrite", ("current_session",), ("rewritten_reply",)),),
    ),
}
