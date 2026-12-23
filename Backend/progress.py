"""Public progress codes. These events carry no business payload or model text."""

from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, ConfigDict

Step = Literal[
    "input_semantic", "input_decision", "output_semantic", "output_decision",
    "input_rules", "output_rules",
    # Previous policies persisted these steps in chat history.
    "input_recheck", "output_recheck",
    "intent_context", "intent_rules", "intent_model", "intent_decision",
    "dispatch", "academic_call", "academic_data",
    "career_call", "career_profile", "career_cases", "career_jobs",
    "reply_model", "reply_assembly",
]
StepState = Literal[
    "running", "done", "allowed", "uncertain", "needs_info", "blocked", "unavailable",
    "partial", "empty", "fallback", "redacted",
]
StepReporter = Callable[[Step, StepState], None]


class StepUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    step: Step
    state: StepState
