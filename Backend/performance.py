"""Request-local chat metrics. Only timings, bounded status codes and counters leave this module."""

import asyncio
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import monotonic
from typing import Literal

import httpx

from .progress import Step, StepState

logger = logging.getLogger("uvicorn.error.changfeng.performance")
Stage = Literal["input_review", "intent", "reply", "output_review", "judge"]


@dataclass
class TurnMetrics:
    status: str = "running"
    calls: list[dict] = field(default_factory=list)
    intent: dict = field(default_factory=dict)
    steps: dict = field(default_factory=dict)
    _starts: dict = field(default_factory=dict)

    def step(self, name: Step, state: StepState) -> None:
        if state == "running":
            self._starts[name] = monotonic()
        elif name in self._starts:
            self.steps[name] = {"ms": elapsed(self._starts.pop(name)), "state": state}


current: ContextVar[TurnMetrics | None] = ContextVar("chat_metrics", default=None)


def elapsed(start: float) -> float:
    return round((monotonic() - start) * 1000, 3)


@contextmanager
def measure_turn(request_id: str) -> Iterator[TurnMetrics]:
    metrics = TurnMetrics()
    token = current.set(metrics)
    start = monotonic()
    try:
        yield metrics
    except asyncio.CancelledError:
        metrics.status = "cancelled"
        raise
    except Exception:
        metrics.status = "error"
        raise
    finally:
        current.reset(token)
        for step in list(metrics._starts):
            metrics.step(step, "unavailable")
        logger.info("chat_perf %s", json.dumps({
            "request_id": request_id, "status": metrics.status, "processing_ms": elapsed(start),
            "steps": metrics.steps, "intent": metrics.intent,
            "model_calls": len(metrics.calls), "calls": metrics.calls,
        }, separators=(",", ":")))


def record_step(step: Step, state: StepState) -> None:
    if metrics := current.get():
        metrics.step(step, state)


def record_intent(**counters: int | bool | str) -> None:
    if metrics := current.get():
        metrics.intent.update(counters)


def read_usage(call: dict, data: dict) -> None:
    """Allowlist numeric metadata. Never estimate queue time from a residual."""
    usage = data.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    for label, native, compatible in (
        ("input_tokens", "prompt_eval_count", "prompt_tokens"),
        ("output_tokens", "eval_count", "completion_tokens"),
    ):
        value = data.get(native, usage.get(compatible))
        if type(value) is int and value >= 0:
            call[label] = value
    for label, key in (
        ("server_ms", "total_duration"), ("load_ms", "load_duration"),
        ("prompt_ms", "prompt_eval_duration"), ("generation_ms", "eval_duration"),
        ("queue_ms", "queue_duration"),
    ):
        value = data.get(key)
        if type(value) is int and 0 <= value < 2**63:
            call[label] = round(value / 1_000_000, 3)


@contextmanager
def model_call(stage: Stage, model: str) -> Iterator[dict]:
    call = {"stage": stage, "model": model, "outcome": "error"}
    if metrics := current.get():
        metrics.calls.append(call)
    start = monotonic()
    try:
        yield call
        call["outcome"] = "ok"
    except asyncio.CancelledError:
        call["outcome"] = "cancelled"
        raise
    except (TimeoutError, httpx.TimeoutException):
        call["outcome"] = "timeout"
        raise
    finally:
        call["wall_ms"] = elapsed(start)
