from __future__ import annotations

from app.data.source import AcademicFacts
from app.schemas.responses import IndicatorSet


def course_key(course: dict) -> tuple[str, str] | None:
    for field in ("course_id", "course_name"):
        value = str(course.get(field) or "").strip()
        if value and value != "None":
            return field, value
    return None


def repeated_courses(courses: list[dict]) -> bool:
    keys = [key for course in courses if (key := course_key(course))]
    return len(keys) != len(set(keys))


def course_average(courses: list[dict] | None) -> float | None:
    if not courses or any(course.get("score") is None for course in courses):
        return None
    return round(sum(float(course["score"]) for course in courses) / len(courses), 2)


def attendance_total(rows: list[dict] | None, field: str) -> int | None:
    if not rows:
        return None
    counts = [row.get(field) for row in rows]
    if any(type(value) is not int or value < 0 for value in counts):
        return None
    return sum(counts)


def calculate_indicators(facts: AcademicFacts) -> IndicatorSet:
    current_average = course_average(facts.current_courses)
    previous_average = course_average(facts.previous_courses)
    score_change = (
        round(current_average - previous_average, 2)
        if current_average is not None and previous_average is not None
        else None
    )
    failed_count = None
    core_failed_count = None
    failed_lower_bound = None
    if facts.current_courses and not repeated_courses(facts.current_courses):
        core = [c for c in facts.current_courses if c.get("course_type") == "core"]
        if all(type(c.get("passed")) is bool for c in facts.current_courses):
            failed_count = sum(not c["passed"] for c in facts.current_courses)
        else:
            # An incomplete transcript can prove a minimum, never an exact total.
            failed_lower_bound = sum(
                1 for c in facts.current_courses if c.get("passed") is False and course_key(c)
            ) or None
        if all(type(c.get("passed")) is bool for c in core):
            core_failed_count = sum(not c["passed"] for c in core)
    absence_count = attendance_total(facts.attendance, "absence_count")
    late_count = attendance_total(facts.attendance, "late_count")
    earned = facts.credits.get("earned_credits") if facts.credits else None
    expected = facts.credits.get("expected_credits") if facts.credits else None
    gap = round(float(expected) - float(earned), 2) if earned is not None and expected is not None else None
    rate = round(float(earned) / float(expected), 4) if earned is not None and expected else None
    remedial = facts.remedial_records
    summary = facts.academic_summary or {}
    return IndicatorSet(
        average_score=current_average,
        previous_average_score=previous_average,
        average_score_change=score_change,
        failed_course_count=failed_count,
        failed_course_lower_bound=failed_lower_bound,
        core_failed_course_count=core_failed_count,
        absence_count=absence_count,
        late_count=late_count,
        earned_credits=earned,
        expected_credits=expected,
        credit_gap=gap,
        credit_completion_rate=rate,
        remedial_course_count=(sum(r.get("type") == "remedial" for r in remedial) if remedial is not None else None),
        retake_course_count=(sum(r.get("type") == "retake" for r in remedial) if remedial is not None else None),
        gpa=summary.get("gpa"),
        rank=summary.get("rank"),
        cet4_score=summary.get("cet4"),
        cet6_score=summary.get("cet6"),
    )
