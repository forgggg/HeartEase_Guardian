from __future__ import annotations

from abc import ABC, abstractmethod

from app.schemas.agent_outputs import (
    AcademicAssessment,
    AssessmentConclusion,
    AssessmentContext,
)
from app.schemas.responses import FollowUpPlan, PossibleCause, Recommendation


QUESTIONS_BY_SIGNAL = {
    "multiple_failed_courses": "哪些未通过的课程最需要支持，具体卡在哪些内容？",
    "core_course_failure": "核心课程中哪些知识点或考核环节需要补强？",
    "attendance_anomaly": "请核对缺勤记录，当时有哪些实际困难？",
    "credit_progress_lag": "还有哪些学分未完成，计划在哪个学期补齐？",
    "score_decline": "与上一学期相比，哪些课程或学习安排发生了变化？",
    "repeated_retake": "目前在重修哪些课程，是否有选课或时间冲突？",
    "repeated_remedial": "补考科目和安排是否已确认，哪些科目需要复习支持？",
}


class AcademicAssessmentAgent(ABC):
    """学业问题研判子智能体接口。"""

    @abstractmethod
    def assess(self, context: AssessmentContext) -> AcademicAssessment: ...


class TemplateAssessmentAgent(AcademicAssessmentAgent):
    """第一阶段的程序模板研判实现，不调用模型。"""

    def assess(self, context: AssessmentContext) -> AcademicAssessment:
        hits = [item for item in context.deterministic_findings if item.status == "hit"]
        unknowns = [
            item for item in context.deterministic_findings if item.status == "unknown"
        ]
        risk_level = (
            context.warning.warning_level
            if context.warning.warning_level != "unknown"
            else "info"
        )
        if risk_level not in {"info", "low", "medium", "high", "critical"}:
            risk_level = "info"
        summary = "；".join(item.conclusion for item in hits) or "现有数据未发现明确学业问题"
        if unknowns or context.profile.missing_fields:
            summary += "；部分数据缺失，结论需补充核实"

        possible_causes = []
        if hits:
            possible_causes.append(
                PossibleCause(
                    hypothesis="学习投入或课程适应情况可能发生变化",
                    needs_verification=True,
                    basis="；".join(
                        f"{item.finding_id}：{'、'.join(item.evidence)}" for item in hits
                    ),
                )
            )
        recommendations: list[Recommendation] = []
        has_warning = context.warning.triggered is True
        has_missing_data = bool(unknowns or context.profile.missing_fields)

        if hits or has_warning:
            related_evidence = [item.finding_id for item in hits]
            related_evidence.extend(context.warning.triggered_rules)
            recommendations.append(
                Recommendation(
                    priority=len(recommendations) + 1,
                    action="由辅导员开展学业约谈",
                    reason="核实学业问题及预警背后的具体原因",
                    related_evidence=list(dict.fromkeys(related_evidence)),
                    follow_up=FollowUpPlan(days_after_review=7, goal="完成约谈并记录已核实的事实"),
                )
            )

        if hits:
            actions = {
                "attendance_anomaly": "核对缺勤节次、请假凭证与销假结果",
                "credit_progress_lag": "核对学分缺口并列出待补课程",
                "score_decline": "比较相邻学期的课程成绩，确定复习重点",
                "repeated_retake": "逐门核实重修报名和考核日期",
                "repeated_remedial": "确认补考科目并安排考前复习",
                "multiple_failed_courses": "确认未通过课程的补考或重修方式",
                "core_course_failure": "优先联系核心课任课教师安排答疑",
            }
            steps = [actions[item.type] for item in hits if item.type in actions]
            failed = [c.course_name for c in context.profile.course_facts if c.passed is False]
            if failed:
                steps.insert(0, "逐门核实" + "、".join(failed[:3]) + "的补修资格")
            if any(item.type == "attendance_anomaly" for item in hits) and failed:
                steps.insert(0, "对照未通过课程和缺勤记录，与学生核对原因")
            recommendations.append(
                Recommendation(
                    priority=len(recommendations) + 1,
                    action="，".join(steps[:3]) or "与学生共同制定短期课程改进计划",
                    reason="，".join(f"{item.conclusion}（实测 {item.actual_value:g}，条件 {item.threshold}）"
                                    for item in hits if item.actual_value is not None) or "核对命中指标",
                    related_evidence=[item.finding_id for item in hits],
                    follow_up=FollowUpPlan(days_after_review=14, goal="按关联问题逐项检查约定的课程改进目标"),
                )
            )

        if has_missing_data:
            missing_evidence = [item.finding_id for item in unknowns]
            missing_evidence.extend(context.profile.missing_fields)
            recommendations.append(
                Recommendation(
                    priority=len(recommendations) + 1,
                    action="补齐缺失数据并安排后续复核",
                    reason="避免将缺失信息误判为无风险",
                    related_evidence=missing_evidence,
                    follow_up=FollowUpPlan(days_after_review=7, goal="核对缺失字段并用补齐的数据重新研判"),
                )
            )

        return AcademicAssessment(
            summary=summary,
            risk_level=risk_level,
            conclusions=[
                AssessmentConclusion(
                    finding_id=item.finding_id,
                    conclusion=item.conclusion,
                    severity=item.severity,
                    priority=item.priority,
                    evidence=item.evidence,
                )
                for item in hits
            ],
            possible_causes=possible_causes,
            questions_to_verify=[
                QUESTIONS_BY_SIGNAL.get(item.type, f"关于「{item.conclusion}」，有哪些情况需要核实？")
                for item in hits
            ] + (["预警涉及的课程、学分或考勤记录是否与教务数据一致？"] if has_warning else []),
            recommendations=recommendations[: context.max_suggestions],
        )


class MockAssessmentAgent(TemplateAssessmentAgent):
    def __init__(self, fail: bool = False, invalid: bool = False) -> None:
        self.fail = fail
        self.invalid = invalid

    def assess(self, context: AssessmentContext) -> AcademicAssessment:
        if self.fail:
            raise RuntimeError("Mock研判智能体不可用")
        if self.invalid:
            raise ValueError("Mock研判智能体输出结构不合法")
        return super().assess(context)
