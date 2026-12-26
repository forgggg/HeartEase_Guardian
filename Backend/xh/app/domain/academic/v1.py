"""PDF V1 field projection for academic feeds. No database or Excel access."""
from typing import Protocol

from app.data.source import AcademicFacts
from app.domain.academic.indicators import calculate_indicators
from app.domain.fenghuo import recent_terms
from app.data.terms import normalize_term

FIELDS = {
    "school_student": "student_id actor_id created_at",
    "student_enrollment": (
        "student_id effective_from student_name school_code school_name campus college_id college_name "
        "major_id major_name major_direction class_name cohort graduation_year enrolled_on graduated_on "
        "degree_id degree_name program_type study_years training_mode learning_mode student_type "
        "enrollment_status counselor_id mentor_id student_roles strengths source_updated_at"),
    "academic_term": "term starts_on ends_on term_label",
    "school_course": "course_id course_name offering_unit catalog_version",
    "school_course_result": (
        "result_id student_id term course_id course_type course_attribute assessment_mode exam_kind "
        "attempt_no score_mark score_raw score grade_point credits passed offering_unit teaching_college "
        "teaching_grade teaching_major teaching_class instructor degree_name data_as_of"),
    "school_attendance": "student_id term course_id absence_count late_count leave_count",
    "school_remedial_record": "student_id term course_id record_type record_status attempts",
    "academic_term_fact": (
        "student_id term average_score gpa rank_text rank_position rank_population rank_scope cet4 cet6 "
        "earned_credits remedial_state missing_fields source_refs data_as_of"),
    "school_credit_progress": "student_id term credit_scope earned_credits expected_credits required_credits data_as_of",
    "academic_cumulative_summary": (
        "student_id summary_kind data_as_of source_ref course_count attempted_credits total_earned_credits "
        "unearned_credits failed_count missing_required missing_college_elective missing_school_elective "
        "missing_other earned_required earned_college_elective earned_school_elective earned_practice "
        "weighted_score gpa rank_text cet4 cet6 teaching_college required_courses_status thesis_status"),
}


class AcademicFeed(Protocol):
    def read(self, student_id: str, term: str) -> dict[str, list[dict]]: ...


def project(table, row):
    return {field: row.get(field) for field in FIELDS[table].split()}


def read_v1(feed: AcademicFeed, student_id: str, term: str) -> dict:
    """Read an already authorized snapshot. The provider selects the applicable enrollment and catalog."""
    packet = feed.read(student_id, term)
    output = {}
    for table in FIELDS:
        if table not in packet:
            continue
        rows = []
        for raw in packet[table]:
            row = project(table, raw)
            if "student_id" in row and row["student_id"] != student_id:
                raise ValueError("学业资料不属于当前学生")
            if "term" in row and normalize_term(row["term"] or "") != normalize_term(term):
                raise ValueError("学期不一致")
            rows.append(row)
        output[table] = rows
    return output


def snapshot(facts: AcademicFacts):
    """Expose only academic fields; keep administrative and contact details out."""
    sid = facts.student["student_id"]
    key = dict(student_id=sid, term=facts.term)
    metrics = calculate_indicators(facts)
    summary = facts.academic_summary or {}
    term_fact = project("academic_term_fact", dict(
        **key, average_score=metrics.average_score, gpa=metrics.gpa, rank_text=summary.get("rank_text", metrics.rank),
        rank_position=summary.get("rank_position"), rank_population=summary.get("rank_population"),
        rank_scope=summary.get("rank_scope"), cet4=metrics.cet4_score, cet6=metrics.cet6_score,
        earned_credits=metrics.earned_credits, remedial_state=summary.get("remedial_state"),
        missing_fields=facts.missing_fields, source_refs=facts.sources, data_as_of=facts.as_of))
    courses = facts.current_courses or []
    history = recent_terms(facts)
    change = None
    if len(history) > 1 and history[0]["average"] is not None and history[1]["average"] is not None:
        change = round(history[0]["average"] - history[1]["average"], 2)
    if courses and not history:
        term_fact["average_score"] = None
        term_fact["missing_fields"] = [*facts.missing_fields, "effective_course_results"]
    failed = [c for c in courses if c.get("passed") is False]
    follow = []
    for row in facts.remedial_records or []:
        follow.append(project("school_remedial_record", {**row, **key,
            "record_type": row.get("record_type", row.get("type")),
            "record_status": row.get("record_status", row.get("status"))}))
    return {
        "academic_term_fact": term_fact,
        "school_course": [project("school_course", c) for c in courses],
        "school_course_result": [project("school_course_result", {**c, **key,
                                  "data_as_of": c.get("data_as_of", facts.as_of)}) for c in courses],
        "school_attendance": [project("school_attendance", {**a, **key}) for a in facts.attendance or []],
        "school_credit_progress": project("school_credit_progress", {**(facts.credits or {}), **key,
                                   "data_as_of": facts.as_of}) if facts.credits else None,
        "school_remedial_record": follow,
        "support": [{
            "course_id": c.get("course_id"), "course_name": c.get("course_name"),
            "records": [r for r in follow if c.get("course_id") and r["course_id"] == c["course_id"]],
            "question": "这门课目前最困难的环节是什么？是否已核对补考或重修安排？",
        } for c in failed],
        "average_score_change": change,
        "failed_course_count": metrics.failed_course_count,
        "absence_count": metrics.absence_count,
    }
