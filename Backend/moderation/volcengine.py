"""Non-streaming text review via Volcengine LLM Shield."""

import json

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .review import SemanticRequest, SemanticResult

PATH = "/v2/moderate"
QUERY = {"Action": "Moderate", "Version": "2025-08-31"}
MAX_TEXT_BYTES = 240_000


class Metadata(BaseModel):
    model_config = ConfigDict(strict=True)

    request_id: str = Field(alias="RequestId", min_length=1)
    error: dict[str, object] | None = Field(default=None, alias="Error")


class Risk(BaseModel):
    model_config = ConfigDict(strict=True)

    category: str = Field(alias="Category")
    label: str = Field(alias="Label")

    @property
    def personal_data(self) -> bool:
        return self.category == "103" or self.label == "10116006"


class RiskInfo(BaseModel):
    risks: list[Risk] | None = Field(default=None, alias="Risks")


class Decision(BaseModel):
    model_config = ConfigDict(strict=True)

    action: int = Field(alias="DecisionType", ge=1, le=5)


class ModerationResult(BaseModel):
    model_config = ConfigDict(strict=True)

    message_id: str = Field(alias="MsgID", min_length=1)
    decision: Decision = Field(alias="Decision")
    risk_info: RiskInfo | None = Field(default=None, alias="RiskInfo")
    degraded: bool = Field(default=False, alias="Degraded")
    degrade_reason: str = Field(default="", alias="DegradeReason")


class ModerationResponse(BaseModel):
    metadata: Metadata = Field(alias="ResponseMetadata")
    result: ModerationResult | None = Field(default=None, alias="Result")


class VolcengineReviewer:
    def __init__(
        self, *, region: str, app_id: str, access_key: str, secret_key: str, timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        try:
            from volcenginesdkllmshield.models.llm_shield_sign import request_sign
        except ImportError as error:
            raise RuntimeError("火山引擎审核依赖未安装，请安装 Backend/moderation/requirements.txt") from error
        self.sign = request_sign
        self.region = region
        self.app_id = app_id
        self.access_key = access_key
        self.secret_key = secret_key
        self.base_url = f"https://{region}.sdk.access.llm-shield.omini-shield.com"
        self.http = httpx.AsyncClient(base_url=self.base_url, timeout=timeout, transport=transport, trust_env=False)

    async def aclose(self) -> None:
        await self.http.aclose()

    async def __call__(self, request: SemanticRequest) -> SemanticResult:
        text = "\n\n".join(request.content.values())
        if not text.strip() or len(text.encode("utf-8")) > MAX_TEXT_BYTES:
            raise ValueError("送审内容为空或超过火山引擎文本长度限制")
        role = "user" if request.direction == "input" else "assistant"
        body = json.dumps({
            "Scene": self.app_id,
            "Message": {"Role": role, "ContentType": 1, "Content": text},
            "UseStream": 0,
        }, ensure_ascii=False).encode("utf-8")
        headers = self.sign(
            {}, self.access_key, self.secret_key, self.region, self.base_url, PATH, QUERY["Action"], body,
        )
        response = await self.http.post(PATH, params=QUERY, headers=headers, content=body)
        response.raise_for_status()
        parsed = ModerationResponse.model_validate_json(response.content)
        result = parsed.result
        if parsed.metadata.error or result is None or result.degraded or result.degrade_reason:
            raise ValueError("火山引擎审核发生错误或未完整完成")

        fields = frozenset(request.content)
        risks = result.risk_info.risks if result.risk_info else None
        action = result.decision.action
        if action == 4 or (action == 2 and risks and all(risk.personal_data for risk in risks)):
            return SemanticResult(verdict="risk", reviewed_fields=fields, risk_labels={"personal_data"})
        if action in (2, 5):
            return SemanticResult(verdict="risk", reviewed_fields=fields, risk_labels={"policy_violation"})
        if action == 3 and risks and any(risk.personal_data for risk in risks):
            return SemanticResult(verdict="uncertain", reviewed_fields=fields, risk_labels={"personal_data"})
        return SemanticResult(verdict="allow", reviewed_fields=fields, risk_labels=set())
