"""Value masking for chat, model requests and approved business questions."""

import re
from functools import lru_cache

from .local_review import Finding, LocalReviewDetector

CONTACT_RULES = {"contact.mobile_cn", "contact.landline_cn", "contact.email"}
CONTACT_PLACEHOLDER = "[联系方式已隐藏]"
MASKED_NOTE = "【已脱敏】"
_LABEL = r"(?:联系方式|手机号码|手机号|手机|联系电话|电话号码|电话|邮箱地址|电子邮箱|电子邮件|邮箱|e-?mail|phone)"
_VALUE = re.escape(CONTACT_PLACEHOLDER)
_FIELD = rf"(?:(?:学生的|我的|他的|她的)?{_LABEL}\s*(?:[:：]|为|是)?\s*)?{_VALUE}"
# Only a standalone field/value pair is incidental. Never remove a predicate,
# a recipient instruction, a scope qualifier, or a request to identify someone.
_NOTE = re.compile(
    rf"(?:^\s*|(?<=[。！？!?])\s*|[,，;；\n]\s*){_FIELD}\s*(?=[,，;；\n。！？!?]|$)",
    re.IGNORECASE,
)
_PAREN_NOTE = re.compile(rf"[（(]\s*{_FIELD}\s*[）)]", re.IGNORECASE)


def question_content(masked: str) -> str:
    """Return the task wording. Even a standalone value has a nonempty semantic input."""
    if CONTACT_PLACEHOLDER not in masked:
        return masked
    text = _NOTE.sub("", _PAREN_NOTE.sub("", masked)).lstrip(" ，,;；\n。！？!?")
    text = re.sub(r"([。！？!?])\s*[,，;；]", r"\1", text)
    text = re.sub(r"([。！？!?])\s*[。！？!?]+$", r"\1", text)
    return text.strip() or MASKED_NOTE


def mask_contacts(text: str, findings: tuple[Finding, ...]) -> str:
    parts: list[str] = []
    end = 0
    for span in findings:
        if span.rule_id not in CONTACT_RULES:
            continue
        if span.start >= end:
            parts.append(text[end:span.start])
        end = max(end, span.end)
    parts.append(text[end:])
    return CONTACT_PLACEHOLDER.join(parts)


@lru_cache(maxsize=1)
def _model_detector() -> LocalReviewDetector:
    return LocalReviewDetector.from_file()


def mask_model_contacts(text: str) -> str:
    """Also cover free text in service evidence before it reaches the reply model."""
    matches = _model_detector().inspect(text, "output").findings
    return mask_contacts(text, matches)
