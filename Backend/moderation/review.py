"""Mask contact values and apply the selected policy to each direction of chat."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from ..campus_queries import NUMBER_READ, VIEW_LABELS, contact_review_context, group_read, profile_read, roster_review_text
from ..progress import Step, StepReporter, StepState
from .local_review import Direction, Finding, LocalReviewDetector
from .redaction import (
    CONTACT_PLACEHOLDER as CONTACT_PLACEHOLDER,
    MASKED_NOTE,
    mask_contacts, mask_model_contacts as mask_model_contacts, question_content,
)

logger = logging.getLogger(__name__)
Decision = Literal["allow", "revise", "block", "unavailable"]
RiskLabel = Literal["personal_data", "policy_violation"]
Reason = Literal[
    "passed", "uncertain_allowed", "policy_risk", "review_unavailable", "contact_context_needed", "private_output",
    # Read legacy results only.
    "safety_unresolved", "clarify_context", "roster_scope", "remove_personal_data",
    "raw_profile", "raw_profile_followup", "remove_contact",
]
REVIEW_STATES: dict[Decision, StepState] = {
    "allow": "allowed", "revise": "needs_info", "block": "blocked", "unavailable": "unavailable",
}


@dataclass(frozen=True)
class ReviewRequest:
    request_id: str
    direction: Direction
    content: dict[str, str]
    approved_question: str | None = None
    student_id_scope: Literal["own", "previous", "individual"] | None = None
    directory_view: Literal["roster", "roster_names", "phone", "email", "contacts"] | None = None


@dataclass(frozen=True)
class SemanticRequest:
    direction: Direction
    content: dict[str, str]
    findings: dict[str, tuple[Finding, ...]]
    approved_question: str | None = None


class SemanticResult(BaseModel):
    model_config = ConfigDict(extra="forbid", revalidate_instances="always")

    verdict: Literal["allow", "risk", "uncertain"]
    reviewed_fields: frozenset[str]
    risk_labels: frozenset[RiskLabel]

    @model_validator(mode="after")
    def check_risks(self) -> "SemanticResult":
        if self.verdict == "risk" and not self.risk_labels:
            raise ValueError("风险判定必须携带已知风险标签")
        if self.verdict == "allow" and self.risk_labels:
            raise ValueError("放行时不能携带风险标签")
        if self.verdict == "uncertain" and "policy_violation" in self.risk_labels:
            raise ValueError("安全判定与风险标签冲突")
        return self


SemanticReviewer = Callable[[SemanticRequest], Awaitable[SemanticResult]]


@dataclass(frozen=True)
class ReviewResult:
    decision: Decision
    reason_code: Reason
    policy_version: str
    risk_labels: frozenset[RiskLabel]
    approved_content: dict[str, str] | None


class ContentReviewer:
    def __init__(self, detector: LocalReviewDetector, semantic: SemanticReviewer | None, timeout: float,
                 *, rules_only: bool = False) -> None:
        self.detector = detector
        self.rules_only = rules_only
        self.semantic = None if rules_only else semantic
        self.timeout = timeout
        self.policy_version = f"{detector.version}/counselor-chat-v9"
        if rules_only:
            self.policy_version += "/rules-only"

    async def review(self, request: ReviewRequest, *, report_step: StepReporter | None = None) -> ReviewResult:
        start = monotonic()
        rule_ids: set[str] = set()
        labels: frozenset[RiskLabel] = frozenset()
        checked: dict[str, str] = {}
        findings: dict[str, tuple[Finding, ...]] = {}
        local_step: Step = "input_rules" if request.direction == "input" else "output_rules"
        semantic_step: Step = "input_semantic" if request.direction == "input" else "output_semantic"
        decision_step: Step = "input_decision" if request.direction == "input" else "output_decision"

        def finish(decision: Decision, reason: Reason, failure: str | None = None) -> ReviewResult:
            if report_step:
                final_state = REVIEW_STATES[decision]
                if self.semantic is not None:
                    report_step(semantic_step, "uncertain" if reason == "uncertain_allowed" else final_state)
                report_step(decision_step, final_state)
            logger.log(
                logging.WARNING if decision == "unavailable" else logging.INFO,
                "Content review request=%s direction=%s policy=%s decision=%s reason=%s "
                "rules=%s risks=%s elapsed_ms=%d failure=%s",
                request.request_id, request.direction, self.policy_version, decision, reason,
                sorted(rule_ids), sorted(labels), round((monotonic() - start) * 1000), failure,
            )
            return ReviewResult(
                decision, reason, self.policy_version, labels, checked if decision == "allow" else None,
            )

        if self.rules_only and report_step:
            report_step(local_step, "running")
        try:
            for key, text in request.content.items():
                matches = self.detector.inspect(text, request.direction).findings
                rule_ids.update(match.rule_id for match in matches)
                checked[key] = mask_contacts(text, matches)
                findings[key] = matches
        except Exception as error:
            if self.rules_only and report_step:
                report_step(local_step, "unavailable")
            return finish("unavailable", "review_unavailable", type(error).__name__)

        if self.rules_only:
            # Never route on an incidental note alone or silently drop a predicate
            # using a number or address. Structured output fields must be exact.
            changed = {key for key in checked if checked[key] != request.content[key]}
            if report_step:
                report_step(local_step, "redacted" if changed else "done")
            if changed:
                labels = frozenset({"personal_data"})
            if request.direction == "input":
                if checked.keys() != {"message"}:
                    return finish("revise", "contact_context_needed")
                text = question_content(checked["message"])
                if not text or text == MASKED_NOTE or CONTACT_PLACEHOLDER in text:
                    return finish("revise", "contact_context_needed")
                checked["message"] = text
            elif changed and (changed != {"text"} or not any(
                    char.isalnum() for char in checked["text"].replace(CONTACT_PLACEHOLDER, ""))):
                return finish("block", "private_output")
            return finish("allow", "passed")

        if self.semantic is None:
            return finish("unavailable", "review_unavailable", "reviewer_not_configured")
        # Keep the approved text for local resolution, send only the bounded operation to the model.
        # Any additional instruction or unknown qualifier stays in the ordinary review flow.
        projected = dict(checked)
        question = question_content(mask_model_contacts(request.approved_question)) if request.approved_question else None
        if request.direction == "input" and checked.keys() == {"message"}:
            projected["message"] = question_content(checked["message"])
        for key, text in projected.items():
            if text != request.content[key]:
                findings[key] = self.detector.inspect(text, request.direction).findings
        if request.direction == "input" and projected.keys() == {"message"}:
            text = projected["message"]
            # A field name is not a supplied value. Only an entire, bounded read
            # can use the directory context; preserve all other requests verbatim.
            fields_only = all(f.rule_id in {"context.phone", "context.email", "context.student_id"}
                              for f in findings["message"])
            if (not findings["message"] or (fields_only and group_read(text))) and (context := roster_review_text(text)):
                projected["message"] = context
                findings = {"message": ()}
            elif fields_only and (number := NUMBER_READ.fullmatch(text)) and (
                    number[2] in {"个人信息", "基本信息", "学生信息", "画像"} or not number[2] and "学号" in text):
                masked = text[:number.start(1)] + "【编号已隐藏】" + text[number.end(1):]
                projected["message"] = ("大学辅导员在校内工作台按学号只读查询一名学生的学籍资料。"
                                        "系统另行核验带班关系与字段权限，仅在登录工作台展示。"
                                        "\n完整提问：" + masked)
            elif fields_only and (read := profile_read(text)):
                projected["message"] = read.review_text
                findings = {"message": ()}
            elif fields_only and (context := contact_review_context(text)):
                projected["message"] = context
        elif question and request.direction == "output" and request.directory_view:
            # Derived only from an executed, scope-checked task. Retain the complete
            # reviewed question; no row, reference or contact value enters moderation.
            label = {"roster": "姓名和班级", "roster_names": "姓名"}.get(request.directory_view)
            if not label:
                label = "脱敏的" + VIEW_LABELS[request.directory_view]
            question = (f"校内辅导员工作台已核验本人带班范围。本轮只读查看{label}，"
                        "只在登录工作台按权限展示，不导出、不外发。\n完整提问：" + question)
        elif (question and request.direction == "output"
              and request.content.get("missing_fields.0") in {"query_fields", "roster_scope"}):
            question = ("校内辅导员工作台正在确认带班查询的范围或字段。本轮只提供说明，"
                        "未查询或展示学生数据。选择后仍须核验权限。\n完整提问：" + question)
        elif question and (context := roster_review_text(question)):
            question = context
        elif question and (read := profile_read(question)):
            question = read.review_text
        elif question and request.direction == "output" and request.student_id_scope:
            # Verified by the backend after execution. Keep every qualifier of an unfamiliar request.
            scope = {"own": "本人所带学生", "previous": "上一轮名册与本人带班范围的交集",
                     "individual": "本人带班范围内的指定学生"}[request.student_id_scope]
            question = (f"大学辅导员在校内工作台只读查询学号，范围为{scope}。系统已核验数据权限。"
                        "学号仅在登录工作台交付时展示，不导出、不外发。\n完整提问：" + question)
        semantic_request = SemanticRequest(request.direction, projected, findings, approved_question=question)
        if report_step:
            report_step(semantic_step, "running")
        try:
            raw = await asyncio.wait_for(self.semantic(semantic_request), timeout=self.timeout)
            result = SemanticResult.model_validate(raw)
            if result.reviewed_fields != checked.keys():
                raise ValueError("语义审核未覆盖全部字段")
        except Exception as error:
            return finish("unavailable", "review_unavailable", type(error).__name__)

        labels = result.risk_labels
        if result.verdict == "risk":
            return finish("block", "policy_risk")
        if result.verdict == "uncertain":
            return finish("allow", "uncertain_allowed")
        return finish("allow", "passed")
