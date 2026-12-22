"""Apply the counselor chat policy to local findings and semantic review results."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from ..progress import Step, StepReporter, StepState
from .local_review import Direction, Finding, LocalReviewDetector

logger = logging.getLogger(__name__)
Decision = Literal["allow", "revise", "block", "unavailable"]
RiskLabel = Literal["personal_data", "policy_violation"]
Reason = Literal[
    "passed", "remove_contact", "contact_context_needed", "remove_personal_data", "private_output",
    "clarify_context", "policy_risk", "review_unavailable",
]
CONTACT_RULES = {"contact.mobile_cn", "contact.email"}
REVIEW_STATES: dict[Decision, StepState] = {
    "allow": "allowed", "revise": "needs_info", "block": "blocked", "unavailable": "unavailable",
}
CONTACT_PLACEHOLDER = "[联系方式已隐藏]"
CONTACT_LABEL = r"(?:联系方式|手机号码|手机号|手机|联系电话|电话号码|电话|邮箱地址|电子邮箱|电子邮件|邮箱|e-?mail|phone)"
MASKED_CONTACT = re.escape(CONTACT_PLACEHOLDER)
CONTACT_REFERENCE = rf"(?:(?:(?:这个|该)?{CONTACT_LABEL}\s*[:：]?\s*)?{MASKED_CONTACT}|(?:这个|该){CONTACT_LABEL})"
CONTACT_FIELD = rf"(?:学生的|我的)?{CONTACT_LABEL}\s*(?:[:：]|为|是)?\s*{MASKED_CONTACT}"
CONTACT_NOTE = re.compile(
    rf"^\s*{CONTACT_FIELD}\s*[,，;；\n。！？!?]|(?:[,，;；\n]|(?<=[。！？!?]))\s*{CONTACT_FIELD}(?=\s*(?:[,，;；\n。！？!?]|$))",
    re.IGNORECASE,
)
CONTACT_USE = re.compile(
    rf"(?:按|根据|通过|用|凭)\s*{CONTACT_REFERENCE}"
    r"\s*(?:来)?\s*(?:查|找|检索|搜索|联系|定位|匹配|验证|登录)"
    rf"|{CONTACT_REFERENCE}\s*(?:对应|属于|是谁|的(?:学生|同学)|(?:能否|能|可以)?定位)"
    rf"|{MASKED_CONTACT}\s*(?:对应|属于|是谁|的(?:学生|同学)|(?:能否|能|可以)?定位)"
    rf"|(?:发送?|转发|寄送?|写信)\s*(?:给|到|至)\s*{CONTACT_REFERENCE}"
    rf"|(?:给|向)\s*{CONTACT_REFERENCE}\s*(?:发|转发|寄|写信)"
    rf"|(?:查(?:询|找)?|搜索|检索)\s*(?:(?:这个|该)?{CONTACT_LABEL}\s*[:：]?\s*)?"
    rf"{MASKED_CONTACT}\s*[。！？?!]?\s*$",
    re.IGNORECASE,
)
CONTACT_WORDING = re.compile(rf"{MASKED_CONTACT}|{CONTACT_LABEL}|我的|学生的|号码|是|为|的", re.IGNORECASE)


@dataclass(frozen=True)
class ReviewRequest:
    request_id: str
    direction: Direction
    content: dict[str, str]
    approved_question: str | None = None


@dataclass(frozen=True)
class SemanticRequest:
    direction: Direction
    content: dict[str, str]
    findings: dict[str, tuple[Finding, ...]]
    approved_question: str | None = None


class SemanticResult(BaseModel):
    model_config = ConfigDict(extra="forbid", revalidate_instances="always")

    verdict: Literal["allow", "risk", "insufficient_context"]
    reviewed_fields: frozenset[str]
    risk_labels: frozenset[RiskLabel]

    @model_validator(mode="after")
    def check_risks(self) -> "SemanticResult":
        if (self.verdict == "risk") != bool(self.risk_labels):
            raise ValueError("风险判定必须携带已知风险标签")
        return self


SemanticReviewer = Callable[[SemanticRequest], Awaitable[SemanticResult]]


@dataclass(frozen=True)
class ReviewResult:
    decision: Decision
    reason_code: Reason
    policy_version: str
    risk_labels: frozenset[RiskLabel]
    approved_content: dict[str, str] | None


def redact_contact(text: str, spans: tuple[Finding, ...]) -> tuple[str, bool]:
    parts: list[str] = []
    end = 0
    for span in spans:
        if span.start >= end:
            parts.append(text[end:span.start])
        end = max(end, span.end)
    parts.append(text[end:])
    return CONTACT_PLACEHOLDER.join(parts), any(character.isalnum() for part in parts for character in part)


def clean_input_contact(text: str, spans: tuple[Finding, ...]) -> str | None:
    masked, has_other_content = redact_contact(text, spans)
    if not has_other_content or CONTACT_USE.search(masked):
        return None
    cleaned = CONTACT_NOTE.sub("", masked).strip()
    cleaned = re.sub(r"([。！？!?])\s*[,，;；]", r"\1", cleaned)
    cleaned = re.sub(r"([。！？!?])\s*[。！？!?]+$", r"\1", cleaned)
    remaining = CONTACT_WORDING.sub("", cleaned)
    return cleaned if any(character.isalnum() for character in remaining) else None


def is_bare_topic(request: SemanticRequest) -> bool:
    if request.direction != "input" or request.content.keys() != {"message"}:
        return False
    text = request.content["message"]
    return any(
        match.category == "political_context"
        and not any(char.isalnum() for char in text[:match.start] + text[match.end:])
        for match in request.findings.get("message", ())
    )


class ContentReviewer:
    def __init__(
        self, detector: LocalReviewDetector, semantic: SemanticReviewer | None, timeout: float,
        *, clarify_safe_topics: bool = False, rules_only: bool = False,
    ) -> None:
        self.detector = detector
        self.semantic = semantic
        self.timeout = timeout
        self.clarify_safe_topics = clarify_safe_topics
        self.rules_only = rules_only
        self.policy_version = f"{detector.version}/counselor-chat-v5"
        if rules_only:
            self.policy_version += "/rules-only"

    async def review(self, request: ReviewRequest, *, report_step: StepReporter | None = None) -> ReviewResult:
        start = monotonic()
        rule_ids: set[str] = set()
        labels: frozenset[RiskLabel] = frozenset()
        checked = dict(request.content)
        local_step: Step = "input_rules" if request.direction == "input" else "output_rules"
        semantic_step: Step = "input_semantic" if request.direction == "input" else "output_semantic"
        decision_step: Step = "input_decision" if request.direction == "input" else "output_decision"
        local_finished = False
        semantic_started = False

        def inspect() -> dict[str, tuple[Finding, ...]]:
            findings = {
                key: self.detector.inspect(text, request.direction).findings
                for key, text in checked.items()
            }
            rule_ids.update(match.rule_id for matches in findings.values() for match in matches)
            return findings

        def finish(
            decision: Decision, reason: Reason, failure: str | None = None,
            *, semantic_state: StepState | None = None,
        ) -> ReviewResult:
            if report_step:
                final_state = REVIEW_STATES[decision]
                if not local_finished:
                    report_step(local_step, final_state)
                if semantic_started:
                    report_step(semantic_step, semantic_state or final_state)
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

        if report_step:
            report_step(local_step, "running")
        findings = inspect()
        contacts = {
            key: tuple(match for match in matches if match.rule_id in CONTACT_RULES)
            for key, matches in findings.items()
            if any(match.rule_id in CONTACT_RULES for match in matches)
        }
        if contacts:
            labels = frozenset({"personal_data"})
            if request.direction == "input":
                if contacts.keys() != {"message"}:
                    return finish("revise", "contact_context_needed")
                cleaned = clean_input_contact(checked["message"], contacts["message"])
                if cleaned is None:
                    return finish("revise", "contact_context_needed")
                checked["message"] = cleaned
            else:
                if contacts.keys() != {"text"}:
                    return finish("block", "private_output")
                checked["text"], has_other_content = redact_contact(checked["text"], contacts["text"])
                if not has_other_content:
                    return finish("block", "private_output")
            findings = inspect()
            if any(m.rule_id in CONTACT_RULES for matches in findings.values() for m in matches):
                if request.direction == "input":
                    return finish("revise", "contact_context_needed")
                return finish("block", "private_output")

        local_finished = True
        if report_step:
            report_step(local_step, "redacted" if checked != request.content else "done")
        semantic_request = SemanticRequest(
            request.direction, dict(checked), findings, approved_question=request.approved_question,
        )

        def finish_allowed() -> ReviewResult:
            if is_bare_topic(semantic_request):
                if self.clarify_safe_topics:
                    return finish("allow", "clarify_context")
                return finish("revise", "clarify_context", semantic_state="allowed")
            return finish("allow", "passed")

        if self.rules_only:
            return finish_allowed()
        if self.semantic is None:
            return finish("unavailable", "review_unavailable", "reviewer_not_configured")
        semantic_started = True
        if report_step:
            report_step(semantic_step, "running")
        try:
            result = await asyncio.wait_for(
                self.semantic(semantic_request),
                timeout=self.timeout,
            )
            result = SemanticResult.model_validate(result)
            if result.reviewed_fields != checked.keys():
                return finish("unavailable", "review_unavailable", "incomplete_review")
        except Exception as error:
            return finish("unavailable", "review_unavailable", type(error).__name__)

        labels |= result.risk_labels
        if result.verdict == "risk":
            if result.risk_labels == {"personal_data"} and request.direction == "input":
                return finish("revise", "remove_personal_data")
            return finish("block", "policy_risk")
        if result.verdict == "insufficient_context":
            return finish("revise" if request.direction == "input" else "block", "clarify_context")
        return finish_allowed()
