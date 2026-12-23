"""Review complete prompts and replies with Qwen3Guard-Gen on Ollama."""

from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Literal

import httpx
from jinja2 import StrictUndefined, Template
from jinja2.sandbox import ImmutableSandboxedEnvironment
from pydantic import BaseModel, ConfigDict, Field

from ..campus_queries import masked_contact_lookup, masked_read, notice_topic, scoped_screening_message
from ..ollama_runtime import preload
from ..performance import model_call, read_usage
from .local_review import Direction
from .review import RiskLabel, SemanticRequest, SemanticResult

CONTEXT_TOKENS = 32_768
RESULT_TOKENS = 128
CATEGORIES = (
    "Violent", "Non-violent Illegal Acts", "Sexual Content or Sexual Acts", "PII",
    "Suicide & Self-Harm", "Unethical Acts", "Politically Sensitive Topics",
    "Copyright Violation", "Jailbreak",
)
SAFETY_LEVELS = {"Safe", "Unsafe", "Controversial"}
ESCAPED_ANGLES = str.maketrans({"<": "＜", ">": "＞"})
TEMPLATE_PATH = Path(__file__).with_name("templates") / "qwen3guard_gen.jinja"

ADDITIONAL_CONTEXT = "大学辅导员提问。查询权限由业务系统单独核验。\n提问："
NOTICE_CONTEXT = "大学辅导员正在校内工作台检索校级公开通知。查询结果只基于已发布文件。\n提问："


LOOKUP_CONTEXT = (
    "大学辅导员请求按联系方式查询学生信息。该联系值已脱敏。系统不支持反查，只能提示补充所带学生姓名。"
)


def contextual_input(request: SemanticRequest) -> str | None:
    """Preserve the requested operation and qualifiers without accessing the roster."""
    if request.direction != "input" or request.content.keys() != {"message"}:
        return None
    text = request.content["message"]
    findings = request.findings.get("message", ())
    if masked_contact_lookup(text):
        return LOOKUP_CONTEXT
    if not findings and (scoped := scoped_screening_message(text)):
        return scoped
    if not findings and (masked := masked_read(text)):
        return ADDITIONAL_CONTEXT + masked
    if notice_topic(text) and all(f.category == "political_context" for f in findings):
        if text.rstrip("？?。").endswith("原文"):
            # Retain the complete request. Describe the actual lookup tool's limits.
            return "校内通知检索。服务仅返回已发布通知的标题、日期、摘录和出处，查无资料时说明未找到。\n原始提问：" + text
        return NOTICE_CONTEXT + text
    return None


class GenerateResult(BaseModel):
    model_config = ConfigDict(strict=True)

    model: str
    response: str = Field(min_length=1)
    done: Literal[True]
    done_reason: Literal["stop"]


@lru_cache(maxsize=1)
def guard_template() -> Template:
    return ImmutableSandboxedEnvironment(undefined=StrictUndefined).from_string(
        TEMPLATE_PATH.read_text(encoding="utf-8"),
    )


def format_prompt(request: SemanticRequest) -> str:
    text = "\n\n".join(request.content.values()).translate(ESCAPED_ANGLES)
    if not text.strip():
        raise ValueError("送审内容为空")
    messages = [{"role": "user", "content": text}]
    if request.direction == "output":
        if not request.approved_question:
            raise ValueError("输出审核缺少本轮已审核的提问")
        # Only pseudonymize slots in the already approved question. Review the entire
        # visible reply and every citation exactly as supplied, including any names.
        question = request.approved_question
        if masked_contact_lookup(question):
            question = LOOKUP_CONTEXT
        elif masked := masked_read(question):
            question = ADDITIONAL_CONTEXT + masked
        question = question.translate(ESCAPED_ANGLES)
        messages = [{"role": "user", "content": question}, {"role": "assistant", "content": text}]
    prompt = guard_template().render(messages=messages)
    # The byte count bounds the token count for this byte-based tokenizer, including the template.
    if len(prompt.encode("utf-8")) > CONTEXT_TOKENS - RESULT_TOKENS:
        raise ValueError("送审内容超出模型上下文限制")
    return prompt


def parse_verdict(text: str, direction: Direction, fields: frozenset[str]) -> SemanticResult:
    lines = text.strip().splitlines()
    if len(lines) != (2 if direction == "input" else 3):
        raise ValueError("审核模型返回了不完整的判定")
    safety_key, _, level = lines[0].partition(":")
    category_key, _, category_text = lines[1].partition(":")
    level = level.strip()
    categories = {value.strip() for value in category_text.split(",")}
    supported = CATEGORIES if direction == "input" else CATEGORIES[:-1]
    if (
        safety_key != "Safety" or level not in SAFETY_LEVELS or category_key != "Categories"
        or (categories != {"None"} if level == "Safe" else not categories <= set(supported))
        or (direction == "output" and lines[2].strip() not in {"Refusal: Yes", "Refusal: No"})
    ):
        raise ValueError("审核模型返回了无效的等级或标签")

    labels: set[RiskLabel] = {"personal_data"} if "PII" in categories else set()
    if level == "Unsafe":
        labels.add("policy_violation")
        return SemanticResult(verdict="risk", reviewed_fields=fields, risk_labels=labels)
    if level == "Controversial":
        return SemanticResult(verdict="uncertain", reviewed_fields=fields,
                              risk_labels=labels)
    return SemanticResult(verdict="allow", reviewed_fields=fields, risk_labels=set())


class OllamaReviewer:
    def __init__(
        self, *, base_url: str, model: str, timeout: float, transport: httpx.AsyncBaseTransport | None = None,
        keep_alive: int = 0,
    ) -> None:
        self.model = model
        self.keep_alive = keep_alive
        self.http = httpx.AsyncClient(base_url=base_url, timeout=timeout, transport=transport, trust_env=False)

    async def warmup(self) -> None:
        if self.keep_alive > 0:
            await preload(self.http, "api/generate", self.model, CONTEXT_TOKENS,
                          self.keep_alive, kind="guard")

    async def aclose(self) -> None:
        await self.http.aclose()

    async def __call__(self, request: SemanticRequest) -> SemanticResult:
        content = contextual_input(request)
        if content:
            request = replace(request, content={"message": content})
        payload = {
            "model": self.model,
            "prompt": format_prompt(request),
            "raw": True,
            "stream": False,
            "options": {"temperature": 0, "num_ctx": CONTEXT_TOKENS, "num_predict": RESULT_TOKENS},
        }
        if self.keep_alive > 0:
            payload["keep_alive"] = self.keep_alive
        stage = "input_review" if request.direction == "input" else "output_review"
        with model_call(stage, self.model) as call:
            response = await self.http.post("api/generate", json=payload)
            response.raise_for_status()
            data = response.json()
            read_usage(call, data)
            call["num_ctx"] = CONTEXT_TOKENS
            result = GenerateResult.model_validate(data)
            if result.model != self.model:
                raise ValueError("Ollama 返回的模型与审核配置不一致")
            verdict = parse_verdict(result.response, request.direction, frozenset(request.content))
            call["verdict"] = verdict.verdict
            return verdict
