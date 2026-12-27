from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from uuid import uuid4
from threading import RLock
from app.data.terms import normalize_term

from app.config import Settings
from app.errors import AppError
from app.domain.fenghuo import RuleSet, evaluate_rules
from app.domain.fenghuo_policy import DEMO_RULES, DEMO_VERSION, TITLE, VERSION, risk_policy
from app.schemas.integrations import FenghuoRequest
from app.schemas.responses import WarningResult
from app.storage.fenghuo_rule_store import RuleStore
from app.storage.warning_store import WarningRecord, WarningStore


_detection_lock = RLock()
_last = {}


def forget_released(directory, student_id, record_id):
    """An identical finding after a verified clearance starts a new incident."""
    with _detection_lock:
        for key, (_, rid) in list(_last.items()):
            if key[:2] == (directory.resolve(), student_id) and rid == record_id:
                del _last[key]


class FenghuoAdapter(ABC):
    @abstractmethod
    def detect(self, request: FenghuoRequest) -> WarningResult: ...


class LocalFenghuoAdapter(FenghuoAdapter):
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def active_rules(self) -> RuleSet:
        active = RuleStore(self.settings.var_dir).active()
        if active:
            return active.ruleset
        ruleset = RuleSet.model_validate_json(
            self.settings.fenghuo_rules_file.read_text(encoding="utf-8")
        )

        policy = risk_policy()
        if (not policy or ruleset.version != DEMO_VERSION or len(ruleset.rules) != len(DEMO_RULES)
                or {r.field for r in ruleset.rules} != DEMO_RULES.keys()):
            raise ValueError("联调规则缺少唯一适用的制度依据")
        for rule in ruleset.rules:
            key, threshold, rule_id = DEMO_RULES[rule.field]
            if (rule.rule_id != rule_id or rule.version != VERSION or rule.source_document != TITLE
                    or rule.source_locator != policy[key].locator or rule.threshold != threshold
                    or rule.operator != ">=" or rule.warning_level != "high" or rule.terms is not None):
                raise ValueError("联调规则与制度依据不一致")
        return ruleset

    def evaluate(self, *, facts: dict, term: str | None) -> WarningResult:
        """Read the same rules as detect without creating an analysis record."""
        return evaluate_rules(self.active_rules(), facts=facts, term=term)

    def detect(self, request: FenghuoRequest) -> WarningResult:
        warning = self.evaluate(facts=request.facts, term=request.term)
        with _detection_lock:
            key = (self.settings.var_dir.resolve(), request.student_id, normalize_term(request.term or ""))
            signature = warning.model_dump_json(exclude={"record_id"})
            prior = _last.get(key)
            if warning.triggered and prior and prior[0] == signature:
                try:
                    stored = WarningStore(self.settings.var_dir).get(prior[1])
                except AppError as exc:
                    if exc.status_code != 404:
                        raise
                else:
                    return stored.warning
            saved = self._save(request, warning)
            if saved.triggered:
                _last[key] = (saved.model_dump_json(exclude={"record_id"}), saved.record_id)
            else:
                _last.pop(key, None)
            return saved

    def _save(self, request, warning):
        warning.record_id = uuid4().hex
        saved = WarningStore(self.settings.var_dir).save(
            WarningRecord(
                request_id=request.request_id, student_id=request.student_id, term=request.term,
                created_at=datetime.now(timezone.utc), warning=warning,
            ),
            is_analysis=request.is_analysis,
        )
        return saved.warning
