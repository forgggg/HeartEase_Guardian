"""Bounded intent diagnostics. Never forward a prompt, rejected value or exception text."""
from contextlib import contextmanager
from contextvars import ContextVar
from enum import Enum
from json import JSONDecodeError

import httpx
from pydantic import ValidationError

from ..performance import record_intent


class Failure(str, Enum):
    TIMEOUT = "timeout"
    TRANSPORT = "transport"
    INVALID_JSON = "invalid_json"
    CONTRACT = "contract"
    MODEL = "model_error"
    SOURCE = "source_part"
    FIELD = "field_source"
    SUBJECT = "subject_conflict"
    PERIOD = "period_conflict"
    DOMAIN = "domain_conflict"
    DEPENDENCY = "dependency"
    NO_CANDIDATE = "no_candidate"


class Rejected(ValueError):
    def __init__(self, reason: Failure, message: str):
        super().__init__(message)
        self.reason = reason


def classify(exc: Exception) -> Failure:
    if isinstance(exc, Rejected):
        return exc.reason
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return Failure.TIMEOUT
    if isinstance(exc, (httpx.HTTPError, OSError)):
        return Failure.TRANSPORT
    if isinstance(exc, JSONDecodeError):
        return Failure.INVALID_JSON
    if isinstance(exc, (ValidationError, ValueError, KeyError, TypeError, IndexError)):
        return Failure.CONTRACT
    return Failure.MODEL


# TestClient propagates the originating context to its application task. Each
# observation is scoped to a single HTTP request, including in concurrent tests.
_sink: ContextVar[list[Failure] | None] = ContextVar("intent_failures", default=None)


@contextmanager
def observe_failures():
    seen: list[Failure] = []
    token = _sink.set(seen)
    try:
        yield seen
    finally:
        _sink.reset(token)


def record_failure(reason: Failure) -> None:
    record_intent(failure_kind=reason.value)
    if (sink := _sink.get()) is not None:
        sink.append(reason)
