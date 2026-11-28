from __future__ import annotations

from .data import source
from .errors import AppError
from .identity import CurrentUser, require_access
from .models import StudentExperience, StudentMatchProfile, StudentProfile


def get_profile(student_id: str, user: CurrentUser) -> StudentProfile:
    """按当前用户的权限查询共享学生画像。"""
    require_access(user, student_id)
    try:
        return source.profile(student_id)
    except KeyError:
        raise AppError(404, "STUDENT_NOT_FOUND", f"学生不存在：{student_id}") from None


def _experience_tags(items: list[StudentExperience], known: bool) -> list[str] | None:
    if not known or any(item.tags is None for item in items):
        return None
    return sorted({tag for item in items for tag in item.tags or []})


def get_matching_profile(student_id: str, user: CurrentUser) -> StudentMatchProfile:
    """独立招聘接口从统一入口读取画像。"""
    return to_match_profile(get_profile(student_id, user))


def to_match_profile(student: StudentProfile) -> StudentMatchProfile:
    """从已读取的画像提取匹配字段。"""
    year = student.grad_year
    return StudentMatchProfile(
        student_id=student.id,
        major_id=student.major_id,
        degree_id=student.degree_id,
        graduation_year=int(year) if len(year) == 4 and year.isascii() and year.isdigit() else None,
        gpa=student.gpa,
        skill_ids=student.skill_ids,
        certificate_ids=student.certificate_ids,
        project_tags=_experience_tags(student.projects, "projects" in student.sources),
        internship_tags=_experience_tags(student.internships, "internships" in student.sources),
        preferences=student.preferences,
        dataset_version=student.dataset_version,
        profile_as_of=student.profile_as_of,
    )
