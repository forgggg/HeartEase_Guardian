"""Counselor-local reminders. Acknowledging a reminder never reviews a school warning."""

import asyncio
import hashlib
import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic
from uuid import uuid4

from ..common.identity import Principal
from ..common.store import SQLiteChatStore
from ..fenghuo.program import visible_plans
from ..fenghuo.screening import Report
from ..xh.app.domain.fenghuo_policy import risk_policy
from .harness import AcademicService, ServiceUnavailable

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Scan:
    report: Report
    checked_at: str
    expires: float
    grant: Principal | None = None


class AlertCenter:
    def __init__(
        self, service: AcademicService, store: SQLiteChatStore, interval: int, owners: set[str],
        *, can_scan: Callable[[str], bool] | None = None,
    ):
        self.can_scan = can_scan
        self.service = service
        self.store = store
        self.interval = interval
        self.locks = {owner: asyncio.Lock() for owner in owners.intersection(service.counselor_map)}
        self.scans: dict[str, Scan] = {}

    def initialize(self):
        if hasattr(self.store, "sync_receipts"):
            return
        with self.store.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS fenghuo_receipt (
                owner TEXT NOT NULL, fingerprint TEXT NOT NULL, event_id TEXT UNIQUE NOT NULL,
                seen INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(owner, fingerprint)
            )""")

    def _sync(self, owner: str, report: Report, acknowledge: str | None) -> list[dict]:
        # Store only the current events' opaque keys and read state. No names or transcripts.
        events = {}
        for item in report.findings:
            key = [owner, self.service.counselor_map[owner], item.ref, item.period, item.level, item.evidence]
            events[hashlib.sha256(json.dumps(key).encode()).hexdigest()] = item
        if hasattr(self.store, "sync_receipts"):
            receipts = self.store.sync_receipts(owner, set(events), acknowledge)
            return [dict(id=receipts[fp][0], label=item.label, category=item.category, level=item.level,
                         evidence=item.evidence, action=item.action, read=receipts[fp][1])
                    for fp, item in events.items()]
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = {r["fingerprint"]: r for r in db.execute(
                "SELECT * FROM fenghuo_receipt WHERE owner=?", (owner,)
            )}
            db.executemany("DELETE FROM fenghuo_receipt WHERE owner=? AND fingerprint=?",
                           [(owner, old) for old in existing.keys() - events.keys()])
            rows = []
            for fingerprint, item in events.items():
                receipt = existing.get(fingerprint)
                event_id = receipt["event_id"] if receipt else uuid4().hex
                if not receipt:
                    db.execute("INSERT INTO fenghuo_receipt(owner,fingerprint,event_id) VALUES(?,?,?)",
                               (owner, fingerprint, event_id))
                if acknowledge == event_id:
                    db.execute("UPDATE fenghuo_receipt SET seen=1 WHERE owner=? AND event_id=?", (owner, event_id))
                rows.append(dict(id=event_id, label=item.label, category=item.category, level=item.level,
                                 evidence=item.evidence, action=item.action,
                                 read=bool(receipt and receipt["seen"]) or acknowledge == event_id))
        return rows

    async def inbox(
        self, owner: str, *, refresh: bool = False, acknowledge: str | None = None,
        check_access: Callable[[], None] | None = None,
    ) -> dict:
        def verify() -> None:
            if check_access:
                check_access()
            elif self.can_scan and not self.can_scan(owner):
                self.scans.pop(owner, None)
                raise PermissionError

        if owner not in self.locks:
            raise PermissionError
        async with self.locks[owner]:
            verify()
            request_id = uuid4().hex
            try:
                scan = self.scans.get(owner)
                grant = self.service.authority(owner) if self.service.authority else None
                if refresh or not scan or scan.grant != grant or monotonic() >= scan.expires:
                    report = await self.service.screen(owner, request_id, "priority")
                    scan = Scan(report, datetime.now(timezone.utc).isoformat(), monotonic() + self.interval, grant)
                refs = set(scan.report.refs)
                if refs and not refs.issubset(await self.service.visible_refs(owner, refs, request_id)):
                    self.scans.pop(owner, None)
                    raise ServiceUnavailable
                if not await asyncio.to_thread(risk_policy):
                    raise ServiceUnavailable
                for item in scan.report.findings:
                    if item.plan:
                        valid = await asyncio.to_thread(visible_plans, {item.ref.removeprefix("xh:")})
                        if any((item.plan.version, item.plan.title, c.locator, c.source_ref, c.quote) not in valid
                               for c in item.plan.clauses):
                            raise ServiceUnavailable
                verify()
                rows = await asyncio.to_thread(self._sync, owner, scan.report, acknowledge)
                verify()
                self.scans[owner] = scan
            except (ServiceUnavailable, sqlite3.Error, OSError, KeyError, ValueError, TypeError) as exc:
                self.scans.pop(owner, None)
                raise ServiceUnavailable from exc
            if acknowledge and not any(r["id"] == acknowledge for r in rows):
                raise LookupError
            return dict(checked_at=scan.checked_at, total=len(refs), incomplete=scan.report.incomplete,
                        unread=sum(not row["read"] for row in rows), items=rows)

    async def run(self):
        # Connections get an immediate first scan on demand. Scheduled scans do not require a session.
        while True:
            await asyncio.sleep(self.interval)
            for owner in self.locks:
                try:
                    await self.inbox(owner, refresh=True)
                except PermissionError:
                    continue
                except Exception as exc:
                    logger.warning("Fenghuo scheduled scan failed (%s)", type(exc).__name__)
