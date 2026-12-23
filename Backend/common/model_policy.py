"""Field projections and outbound controls for the chat application's three model purposes."""

import json
import logging
import re
from dataclasses import replace
from pathlib import Path
from typing import Literal

import httpx

from ..changfeng.conversation import ConversationModel
from ..changfeng.reply_model import Evidence, ReplyModel
from ..intent.service import ModelRecognizer
from ..intent.models import ConversationIntent, ModelContext, SemanticContext
from ..moderation.review import SemanticRequest, SemanticReviewer, mask_model_contacts
from ..moderation.volcengine import QUERY
from .config import read_policy_json

Purpose = Literal["review", "intent", "reply"]
logger = logging.getLogger(__name__)
OUTPUT_FIELD = re.compile(r"text|citations\.\d+\.(?:title|locator|version|quote)|missing_fields\.\d+")
IDENTIFIER = re.compile(r"(?<!\w)[a-f0-9]{32}(?!\w)|(?<!\d)(?:\d{17}[\dXx]|\d{12}|\d{10})(?!\d)")


def model_text(text: str) -> str:
    return IDENTIFIER.sub("【编号已隐藏】", mask_model_contacts(text))


def review_projection(review: SemanticReviewer) -> SemanticReviewer:
    async def run(request: SemanticRequest):
        # Fail closed on unexpected fields, rather than approving a partial review.
        if request.direction == "input":
            if request.content.keys() != {"message"}:
                raise ValueError("输入送审字段异常")
        elif request.direction != "output" or "text" not in request.content or not all(
            OUTPUT_FIELD.fullmatch(k) for k in request.content
        ):
            raise ValueError("输出送审字段异常")
        content = {k: model_text(v) for k, v in request.content.items()}
        question = request.approved_question if request.direction == "output" else None
        return await review(SemanticRequest(
            direction=request.direction, content=content,
            findings={k: request.findings.get(k, ()) for k in content},
            approved_question=model_text(question) if question else None,
        ))
    return run


def intent_projection(recognize: ModelRecognizer) -> ModelRecognizer:
    async def run(text: str, context: ModelContext):
        flags: ModelContext = {key: context.get(key) is True for key in ("has_subject", "has_approved_reply")}
        if "semantic" in context:
            # Rebuild a closed, enum-only structure. Never forward the session snapshot or a free-form dictionary.
            value = context["semantic"]
            if not isinstance(value, dict):
                raise ValueError("无效的意图语义上下文")
            flags["semantic"] = SemanticContext.model_validate(value).model_dump(mode="json", exclude_none=True)
        return await recognize(model_text(text), flags)
    return run


def conversation_projection(generate: ConversationModel) -> ConversationModel:
    async def run(intent: ConversationIntent, question: str) -> str:
        return await generate(intent, model_text(question))
    return run


def reply_projection(reply: ReplyModel) -> ReplyModel:
    async def run(question: str, evidence: tuple[Evidence, ...]):
        safe = tuple(replace(
            item, text=model_text(item.text), focus_job=model_text(item.focus_job),
            choices=tuple(model_text(choice) for choice in item.choices),
        ) for item in evidence)
        return await reply(model_text(question), safe)
    return run


def guard_client(client: httpx.AsyncClient, policy_file: Path, purpose: Purpose, *, cloud_review=False) -> None:
    """Check the final HTTP request, including warmup. Never trust the configured base URL alone."""
    async def check(request: httpx.Request) -> None:
        try:
            policy = read_policy_json(policy_file)
            entry = policy[purpose]
            target = httpx.URL(entry["url"])
            if (not target.host or target.scheme not in {"http", "https"} or target.userinfo
                    or target.query or target.fragment or request.method != "POST"):
                raise ValueError
            payload = json.loads(request.content)
            if cloud_review:
                if purpose != "review" or target.scheme != "https":
                    raise ValueError
                target = target.copy_merge_params(QUERY)
                field, key = "scene", "Scene"
            else:
                field = key = "model"
            if (request.url != target or set(entry) != {"url", field}
                    or not isinstance(entry[field], str) or not entry[field].strip()
                    or payload[key] != entry[field]):
                raise ValueError
        except (OSError, KeyError, TypeError, ValueError, httpx.InvalidURL, RecursionError):
            logger.warning("model_request denied purpose=%s", purpose)
            raise httpx.RequestError("模型访问策略未授权该请求") from None

    client.event_hooks["request"].append(check)
