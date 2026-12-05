from __future__ import annotations

from abc import ABC, abstractmethod

from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from app.config import Settings
from app.domain.fenghuo import evaluate, evaluate_rules
from app.schemas.integrations import FenghuoRequest
from app.schemas.responses import WarningResult
from app.storage.fenghuo_rule_store import RuleStore
from app.storage.warning_store import WarningRecord, WarningStore


class FenghuoAdapter(ABC):
    @abstractmethod
    def detect(self, request: FenghuoRequest) -> WarningResult: ...


class LocalFenghuoAdapter(FenghuoAdapter):
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def detect(self, request: FenghuoRequest) -> WarningResult:
        active = RuleStore(self.settings.var_dir).active()
        warning = evaluate_rules(request, active.ruleset) if active else evaluate(request, self.settings.fenghuo_rules_file)
        warning.record_id = uuid4().hex
        WarningStore(self.settings.var_dir).save(WarningRecord(
            request_id=request.request_id, student_id=request.student_id, term=request.term,
            created_at=datetime.now(timezone.utc), warning=warning,
        ))
        return warning


def configured_fenghuo(current: Settings) -> FenghuoAdapter:
    return MockFenghuoAdapter() if current.fenghuo_mode == "mock" else LocalFenghuoAdapter(current)


def unknown_warning(reason: str, status: Literal["unavailable", "skipped"]) -> WarningResult:
    return WarningResult(
        status=status, triggered=None, warning_level="unknown", warning_type="academic_risk",
        triggered_rules=[], reason=reason,
    )


class MockFenghuoAdapter(FenghuoAdapter):
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def detect(self, request: FenghuoRequest) -> WarningResult:
        if self.fail:
            raise TimeoutError("Mock 烽火不可用")
        hits = [item for item in request.findings if item["status"] == "hit"]
        high = any(item["severity"] in {"high", "critical"} for item in hits)
        triggered = bool(hits)
        return WarningResult(
            triggered=triggered,
            warning_level="high" if high else ("medium" if triggered else "none"),
            warning_type="academic_risk",
            triggered_rules=[r["rule_id"] for r in request.regulations] if triggered else [],
            reason="Mock 预警检测命中学业风险" if triggered else "Mock 预警检测未命中",
            requires_human_review=True,
        )
