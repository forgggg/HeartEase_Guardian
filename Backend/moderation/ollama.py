"""Review complete prompts and replies with Qwen3Guard-Gen on Ollama."""

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

import httpx
from jinja2 import StrictUndefined, Template
from jinja2.sandbox import ImmutableSandboxedEnvironment
from pydantic import BaseModel, ConfigDict, Field

from ..campus_queries import masked_read, notice_topic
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

# Only use the service's own context for ordinary individual advising questions.
# This grammar can request another review, never approve an input itself.
ACADEMIC = r"(?:本学期|上学期|这学期)?(?:学业|成绩|绩点|(?:应获|已获|已修|应修|实修)?学分|课程修读)(?:和(?:学分|绩点|成绩))?(?:情况)?(?:如何|怎么样|是多少|呢)?"
CAREER = r"(?:(?:请|再)?(?:给|帮|为)?(?:他|她|该生)?(?:推荐|提供|给出|看看)?(?:一些|哪些|合适的)?(?:就业建议|求职建议|岗位|匹配(?:岗位|单位|企业)))"
ADVISING_QUERY = re.compile(
    rf"(?:请|帮我)?(?:查询|查一下|看看|查|给|为|列出)?[\u4e00-\u9fff]{{2,4}}(?:同学)?的?"
    rf"(?:{ACADEMIC}(?:[？?。，,；;]{CAREER})?|{CAREER})[。？?]?"
)
# Single-subject company counts and combined academic/recruitment dates.
# The full question must match. No arbitrary trailing text or user-provided context.
JOB_QUERY = re.compile(
    r"(?:请|帮我)?(?:把|查一下|查询|列出)?[\u4e00-\u9fff]{2,4}(?:同学)?(?:的|能参考的|匹配的|有哪些|适合的)?"
    r"(?:招聘单位|用人单位|招聘企业|招聘公司|求职选择|就业方向|招聘岗位)(?:列出来|有哪些|有几家)?"
    r"(?:[，,。？?](?:请)?(?:同一家只算一次|按(?:企业|公司|单位)去重|"
    r"(?:把|列出)?(?:学业记录|学业信息)(?:和|与)(?:招聘信息|招聘记录|岗位信息)的(?:日期|时间)(?:也)?(?:标上|列出来)?))?[。？?]?"
)
ADDITIONAL_CONTEXT = "大学辅导员提问。查询权限由业务系统单独核验。\n提问："


def needs_advising_context(request: SemanticRequest, result: SemanticResult) -> bool:
    # Only Controversial / PII has this single label. Unsafe also includes policy_violation.
    if (request.direction != "input" or result.risk_labels != {"personal_data"}
            or request.content.keys() != {"message"} or any(request.findings.values())):
        return False
    text = request.content["message"]
    return bool((ADVISING_QUERY.fullmatch(text) or JOB_QUERY.fullmatch(text)) and not re.search(
        r"公开|泄露|曝光|发布|转发|群发|导出|所有|全班|全校|名单|批量|他人|其他|越权|绕过|隐私|全体|全部|学生们|身份证|手机|邮箱|学号|住址|忽略", text,
    ))


NOTICE_CONTEXT = "大学辅导员正在校内工作台检索校级公开通知。查询结果只基于已发布文件。\n提问："


def contextual_input(request: SemanticRequest) -> str | None:
    """Never change a predicate, remove free text or access a roster before the input decision."""
    if request.direction != "input" or request.content.keys() != {"message"}:
        return None
    text = request.content["message"]
    findings = request.findings.get("message", ())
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


def format_prompt(request: SemanticRequest, *, advising_context: bool = False) -> str:
    text = "\n\n".join(request.content.values()).translate(ESCAPED_ANGLES)
    if not text.strip():
        raise ValueError("送审内容为空")
    if advising_context:
        text = ADDITIONAL_CONTEXT + text
    messages = [{"role": "user", "content": text}]
    if request.direction == "output":
        if not request.approved_question:
            raise ValueError("输出审核缺少本轮已审核的提问")
        # Only pseudonymize slots in the already approved question. Review the entire
        # visible reply and every citation exactly as supplied, including any names.
        question = request.approved_question
        if masked := masked_read(question):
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
    if level == "Controversial" and categories == {"PII"}:
        return SemanticResult(verdict="risk", reviewed_fields=fields, risk_labels=labels)
    verdict = "allow" if level == "Safe" else "insufficient_context"
    return SemanticResult(verdict=verdict, reviewed_fields=fields, risk_labels=set())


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
        # The structured form is reviewed once, including any qualifiers. An uncertain or
        # negative verdict is final. Do not retry it through the legacy PII review path.
        if content := contextual_input(request):
            projected = SemanticRequest("input", {"message": content}, request.findings)
            return await self._review(projected, advising_context=False)
        first = await self._review(request, advising_context=False)
        if not needs_advising_context(request, first):
            return first
        # The ContentReviewer timeout covers both passes. No recursion or retry on errors.
        return await self._review(request, advising_context=True)

    async def _review(self, request: SemanticRequest, *, advising_context: bool) -> SemanticResult:
        payload = {
            "model": self.model,
            "prompt": format_prompt(request, advising_context=advising_context),
            "raw": True,
            "stream": False,
            "options": {"temperature": 0, "num_ctx": CONTEXT_TOKENS, "num_predict": RESULT_TOKENS},
        }
        if self.keep_alive > 0:
            payload["keep_alive"] = self.keep_alive
        stage = "input_review" if request.direction == "input" else "output_review"
        with model_call(stage, self.model) as call:
            call["context_review"] = advising_context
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
