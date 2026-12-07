from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from uuid import uuid4

from app.config import Settings
from app.domain.fenghuo import RuleSet, evaluate_rules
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
        ruleset = active.ruleset if active else RuleSet.model_validate_json(
            self.settings.fenghuo_rules_file.read_text(encoding="utf-8")
        )
        warning = evaluate_rules(ruleset, facts=request.facts, term=request.term)
        warning.record_id = uuid4().hex
        saved = WarningStore(self.settings.var_dir).save(
            WarningRecord(
                request_id=request.request_id, student_id=request.student_id, term=request.term,
                created_at=datetime.now(timezone.utc), warning=warning,
            ),
            is_analysis=request.is_analysis,
        )
        return saved.warning
