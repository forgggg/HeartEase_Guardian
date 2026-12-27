from __future__ import annotations

from app.agents.profile import AcademicProfileAgent
from app.data.source import AcademicDataSource
from app.errors import AppError
from app.domain.academic.indicators import require_quality
from app.schemas.agent_outputs import AcademicProfile
from app.storage.profile_store import JsonAcademicProfileStore


class AcademicProfileService:
    """Stable seam for resolving, authorizing, generating and persisting a profile."""

    def __init__(self, source: AcademicDataSource, agent: AcademicProfileAgent, store: JsonAcademicProfileStore) -> None:
        self.source = source
        self.agent = agent
        self.store = store

    def get_or_refresh(self, counselor_id: str, student_ref: str) -> AcademicProfile:
        resolution = self.source.resolve_student(student_ref)
        if not resolution.candidates:
            raise AppError(404, "STUDENT_NOT_FOUND", "未找到唯一学生")
        authorized = [
            candidate
            for candidate in resolution.candidates
            if self.source.is_authorized(counselor_id, candidate.student_id)
        ]
        if not authorized:
            raise AppError(403, "UNAUTHORIZED_SCOPE", "辅导员无权访问该学生数据")
        if len(authorized) > 1:
            raise AppError(
                409,
                "STUDENT_NAME_AMBIGUOUS",
                "找到多个同名学生，请根据班级和学号选择",
                details={
                    "candidates": [
                        {"student_id": item.student_id, "class_name": item.class_name}
                        for item in authorized
                    ]
                },
            )
        student_id = authorized[0].student_id
        facts = self.source.get_latest_facts(student_id)
        if facts is None:
            raise AppError(404, "STUDENT_NOT_FOUND", "未找到学生")
        if facts.current_courses is None and facts.attendance is None and facts.credits is None:
            raise AppError(503, "ACADEMIC_DATA_UNAVAILABLE", "关键学业数据全部不可用")
        require_quality(facts, student_id, facts.term)
        return self.store.save(self.agent.build_profile(facts))
