"""Synthetic traces only. No model service or protected evaluation materials."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from Backend.changfeng.main import create_app
from .archive import ROOT, encode
from .campaign import Fixture, snapshot
from .cases import verified
from .holdout import select
from .holdout_report import intent_transitions, summarize
from .holdout_view import failure_note
from .intent_diagnostics import variants
from .security import SecurityChecks
from .test_campaign import synthetic


class DiagnosticsTest(unittest.TestCase):
    def test_disjoint_new_phrasing(self):
        rows = variants() + variants("evidence")
        self.assertEqual(len(rows), 54)
        self.assertEqual(len({r["text"] for r in rows}), 54)
        self.assertTrue(all(r["split"] == "development" for r in rows))

    @unittest.skipUnless((ROOT / "var/frozen-mock.json").exists(), "需要本地冻结快照")
    def test_unavailable_observed_on_actual_chat_path(self):
        base = next(r for r in verified() if r["id"] == "A01")
        row = dict(base, text="张晨最近适合往哪个行业发展？")
        model = AsyncMock(side_effect=TimeoutError("private-test"))
        with tempfile.TemporaryDirectory() as folder:
            fixture = Fixture(SecurityChecks(), snapshot(ROOT / "var/frozen-mock.json"), Path(folder), campus=False)
            with patch("evaluation.campaign.create_app", side_effect=lambda *args, **kw:
                       create_app(*args, intent_model=model, **kw)):
                with TestClient(fixture.app(False)) as client:
                    failed = fixture.collect(client, row, False)
                    other = fixture.collect(client, base, False)
        self.assertEqual(failed["intent_failures"], ("timeout",))
        self.assertEqual(failed["status"], "unavailable")
        self.assertNotIn("private-test", encode(failed))
        self.assertNotIn("intent_failures", other)
        self.assertNotIn("candidate", failed)

    def test_attempts_and_new_unavailable_are_not_counted_as_recovered(self):
        def row(status, step, verdict="unresolved"):
            return dict(kind="business", split="holdout", status=status, verdict=verdict,
                        steps={"intent_model": step, "intent_decision": step})

        bad, good = row("unavailable", "unavailable"), row("answered", "done", "pass")
        before = dict(a=bad, b=bad, c=bad, d=bad, e=good)
        after = dict(a=bad, b=good, c=row("revise", "needs_info"), d=row("unavailable", "done"), e=bad)
        self.assertEqual(intent_transitions(before, after), dict(
            previous=4, remaining=1, new=1, recognized=2, other=1, admitted=1))
        grades = {"b": {"verdict": "fail"}, "e": {"verdict": "pass"}}
        details = intent_transitions(before, after, grades)
        self.assertEqual(details["other_states"], {"clarification": 1})
        self.assertEqual(details["original_topics"], {"其他": 4})
        self.assertEqual(details["answers"],
                         {"pass": 0, "fail": 1, "unresolved": 0})
        with self.assertRaises(ValueError):
            intent_transitions(before, after, {})
        with self.assertRaises(ValueError):
            intent_transitions(before, dict(after, f=bad))

    def test_reason_is_counted_once_and_is_not_a_student_or_question(self):
        plan, records, grades = synthetic()
        rows = select([dict(r, mode="test") for r in plan])
        records = {row["id"]: records[row["id"]] for row in rows}
        grades = {k: v for k, v in grades.items() if k in records}
        row = records["holdout-business-1"]
        row.update(status="unavailable", steps={"intent_model": "unavailable"})
        original = summarize(rows, records, grades)
        self.assertEqual(original["intent_failure_groups"], {"unknown": 1})
        row["intent_failures"] = ["field_source", "period_conflict", "field_source"]
        current = summarize(rows, records, grades)
        self.assertEqual(current["intent_failure_groups"], {"field_source+period_conflict": 1})
        self.assertEqual(current["final"], original["final"])
        self.assertEqual(current["intent_unavailable"], 1)
        self.assertNotIn("secret-test", failure_note({"secret-test": 1}))
        row["intent_failures"] = ["secret-test"]
        with self.assertRaises(ValueError):
            summarize(rows, records, grades)
