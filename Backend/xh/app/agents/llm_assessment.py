import json
from typing import Annotated

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.agents.assessment import AcademicAssessmentAgent, TemplateAssessmentAgent
from app.config import Settings
from app.schemas.agent_outputs import AcademicAssessment, AssessmentContext


PlanText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]


class DraftAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    priority: int = Field(strict=True, ge=1, le=3)
    action: PlanText
    goal: PlanText


class CounselingDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    questions: list[PlanText] = Field(max_length=8)
    actions: list[DraftAction] = Field(max_length=3)


class DeepSeekAssessmentAgent(AcademicAssessmentAgent):
    """Uses DeepSeek to draft counseling language from program-verified inputs."""

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    def assess(self, context: AssessmentContext) -> AcademicAssessment:
        baseline = TemplateAssessmentAgent().assess(context)
        if not baseline.recommendations:
            return baseline
        if self.settings.llm_provider != "deepseek" or not self.settings.llm_api_key.strip():
            raise ValueError("DeepSeek provider or API key is not configured")
        payload = {
            "signals": [
                {"type": f.type, "status": f.status, "value": f.actual_value, "threshold": f.threshold}
                for f in context.deterministic_findings
                if f.status in {"hit", "unknown"}
            ],
            "warning_triggered": context.warning.triggered,
            "steps": [
                {"priority": r.priority, "action": r.action, "goal": r.follow_up.goal}
                for r in baseline.recommendations
            ],
        }
        with httpx.Client(
            timeout=self.settings.llm_timeout_seconds,
            transport=self.transport or httpx.HTTPTransport(retries=self.settings.llm_max_retries),
        ) as client:
            response = client.post(
                self.settings.llm_base_url.rstrip("/") + "/chat/completions",
                headers={"Authorization": f"Bearer {self.settings.llm_api_key}"},
                json={
                    "model": self.settings.llm_model,
                    "temperature": self.settings.llm_temperature,
                    "max_tokens": 1200,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": (
                            "你为辅导员起草学业辅导方案。基于输入改写每个步骤，"
                            "保持顺序、用途和优先级。仅针对已知信号提问，"
                            "不要编造事实、归因、制度或正式预警。生成 JSON，格式为"
                            '{"questions":["约谈问题"],"actions":[{"priority":1,'
                            '"action":"可执行建议","goal":"可核实的复查目标"}]}。'
                        )},
                        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                    ],
                },
            )
            response.raise_for_status()
            choice = response.json()["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError("DeepSeek response did not complete")
        draft = CounselingDraft.model_validate_json(choice["message"]["content"])
        if [a.priority for a in draft.actions] != [r.priority for r in baseline.recommendations]:
            raise ValueError("DeepSeek response changed recommendation priorities")
        for recommendation, action in zip(baseline.recommendations, draft.actions, strict=True):
            recommendation.action = action.action
            recommendation.follow_up.goal = action.goal
        if baseline.questions_to_verify and draft.questions:
            baseline.questions_to_verify = draft.questions
        return baseline
