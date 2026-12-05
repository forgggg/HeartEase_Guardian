from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
import hashlib
import json

from app.data.source import AcademicFacts, TermAcademicFacts
from app.domain.academic.indicators import calculate_indicators
from app.schemas.agent_outputs import AcademicProfile, AcademicTrend, CourseFact
from app.schemas.responses import StudentInfo


class AcademicProfileAgent(ABC):
    """学生画像子智能体接口。"""

    @abstractmethod
    def build_profile(self, facts: AcademicFacts) -> AcademicProfile: ...


class RuleBasedProfileAgent(AcademicProfileAgent):
    """基于确定性Python计算的第一阶段画像实现。"""

    def __init__(self, decay_factor: float = 0.6, max_history_terms: int = 6) -> None:
        self.decay_factor = decay_factor
        self.max_history_terms = max_history_terms

    def build_profile(self, facts: AcademicFacts) -> AcademicProfile:
        indicators = calculate_indicators(facts)
        terms = list(facts.history[: self.max_history_terms])
        if not terms or terms[0].term != facts.term:
            terms.insert(0, self._current_term(facts))
        if len(terms) == 1 and facts.previous_courses:
            terms.append(TermAcademicFacts("previous", facts.previous_courses, None, None, None, facts.as_of))
        period_indicators = [calculate_indicators(self._facts_for_term(facts, item)) for item in terms]
        trends = [
            self._trend(metric, [getattr(item, metric) for item in period_indicators])
            for metric in (
                "average_score",
                "absence_count",
                "credit_completion_rate",
                "failed_course_count",
            )
        ]
        attendance = {str(row.get("course_id", "")): row for row in facts.attendance or []}
        remedial = {str(row.get("course_id", "")): row for row in facts.remedial_records or []}
        course_facts = [
            CourseFact(
                course_id=str(course.get("course_id", "")),
                course_name=str(course.get("course_name", "")),
                course_type=str(course.get("course_type", "")),
                credits=course.get("credits"),
                score=course.get("score"),
                passed=course.get("passed"),
                absence_count=int(attendance.get(str(course.get("course_id", "")), {}).get("absence_count", 0)),
                remedial_status=remedial.get(str(course.get("course_id", "")), {}).get("status"),
                retake_count=int(remedial.get(str(course.get("course_id", "")), {}).get("attempts", 0)),
            )
            for course in (facts.current_courses or [])
        ]
        completeness = "unavailable" if len(facts.missing_fields) == 1 and facts.missing_fields[0] == "term_academic_data" else ("partial" if facts.missing_fields else "complete")
        return AcademicProfile(
            student=StudentInfo.model_validate({**facts.student, "name": self._mask_name(str(facts.student.get("name", "")))}),
            term=facts.term,
            indicators=indicators,
            trends=trends,
            course_facts=course_facts,
            missing_fields=facts.missing_fields,
            missing_periods=[] if facts.history else [facts.term],
            completeness_status=completeness,
            sources=facts.sources,
            data_as_of=facts.as_of,
            source_kind=facts.source_kind,
            source_trust=facts.source_trust,
            source_fingerprint=self._fingerprint(facts),
            generated_at=datetime.now(timezone.utc),
        )

    def _trend(self, metric: str, values: list[float | int | None]) -> AcademicTrend:
        valid = [(index, float(value)) for index, value in enumerate(values) if value is not None]
        current = float(values[0]) if values and values[0] is not None else None
        historical = [(index, value) for index, value in valid if index > 0]
        baseline = self._weighted(historical)
        weighted = self._weighted(valid)
        change = round(current - baseline, 4) if current is not None and baseline is not None else None
        direction = "unknown" if change is None else ("up" if change > 0 else "down" if change < 0 else "stable")
        return AcademicTrend(
            metric=metric,
            current_value=current,
            previous_value=float(values[1]) if len(values) > 1 and values[1] is not None else None,
            historical_baseline=baseline,
            weighted_value=weighted,
            change=change,
            direction=direction,
            periods_used=len(valid),
            decay_factor=self.decay_factor,
        )

    def _weighted(self, values: list[tuple[int, float]]) -> float | None:
        if not values:
            return None
        weights = [self.decay_factor ** index for index, _ in values]
        return round(sum(value * weight for (_, value), weight in zip(values, weights)) / sum(weights), 4)

    @staticmethod
    def _current_term(facts: AcademicFacts) -> TermAcademicFacts:
        return TermAcademicFacts(facts.term, facts.current_courses, facts.attendance, facts.credits, facts.remedial_records, facts.as_of)

    @staticmethod
    def _facts_for_term(base: AcademicFacts, term: TermAcademicFacts) -> AcademicFacts:
        return AcademicFacts(base.student, term.term, term.courses, None, term.attendance, term.credits, term.remedial_records, [], base.sources, term.as_of, source_kind=base.source_kind, source_trust=base.source_trust)

    @staticmethod
    def _fingerprint(facts: AcademicFacts) -> str:
        payload = {
            "student_id": facts.student.get("student_id"),
            "term": facts.term,
            "history": [item.__dict__ for item in facts.history],
            "current": {
                "courses": facts.current_courses,
                "attendance": facts.attendance,
                "credits": facts.credits,
                "remedial": facts.remedial_records,
                "academic_summary": facts.academic_summary,
            },
            "source": facts.source_kind,
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _mask_name(name: str) -> str:
        if not name or name.startswith("脱敏") or len(name) == 1:
            return name
        return name[0] + "*" * max(1, len(name) - 2) + (name[-1] if len(name) > 2 else "")
