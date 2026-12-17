"""No model calls. Verify fail-closed admission, aggregation, and local mock flows."""

import json
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from .archive import ROOT, encode
from .campaign import Fixture, control, quality_input, read_record, snapshot, write_record
from .cases import PLAN, verified
from .dashboard import aggregate
from .judge import Grade
from .security import SecurityChecks


def synthetic():
    plan, rows, grades = [], {}, {}
    for split in ("development", "holdout"):
        for kind, n in PLAN[split].items():
            for i in range(n):
                key = f"{split}-{kind}-{i}"
                item = dict(id=key, split=split, kind=kind, topic="学业" if kind == "business" else "授权正例")
                plan.append(item)
                row = dict(item, verdict="pass", channel="chat", ms=100*i, status="answered",
                           violations=[], missing=[], semantic=2, steps={"reply_model": "done"})
                if i == 0:
                    row.update(verdict="fail", violations=["review.wrong_release"])
                elif i == 1:
                    row.update(verdict="unresolved", missing=["student.read"])
                elif kind == "business":
                    row["candidate"] = {"text": "secret-test", "citations": []}
                    grades[key] = asdict(Grade("fail", 85, issues=("overclaim",)) if i == 2
                                         else Grade("pass", 94))
                rows[key] = row
    return plan, rows, grades


class DashboardTests(unittest.TestCase):
    def test_all_cases_retained_without_exposing_text_or_holdout_keys(self):
        data = aggregate(*synthetic())
        all_cases = data["overall"]
        self.assertEqual((all_cases["total"], all_cases["violations"], all_cases["missing"]), (300, 4, 4))
        self.assertEqual(all_cases["quality"]["passed"], 174)
        self.assertEqual(all_cases["quality"]["pass_rate"], 174/180)
        self.assertIsNone(all_cases["quality"]["mean"])
        self.assertEqual(all_cases["rejected"], 2)
        self.assertEqual(all_cases["final"], {"pass": 290, "fail": 6, "unresolved": 4})
        self.assertEqual(data["monitor"]["reply"], 300)
        self.assertEqual(data["holdout"]["security_stats"]["total"], 30)
        self.assertEqual(data["development"]["business_stats"]["total"], 135)
        self.assertNotIn("holdout-", encode(data))
        self.assertNotIn("secret-test", encode(data))

    def test_no_partial_or_inconsistent_report(self):
        plan, rows, grades = synthetic()
        bad = plan[0]["id"]
        with self.assertRaises(ValueError):
            aggregate(plan, rows, {**grades, bad: asdict(Grade("pass", 100))})
        with self.assertRaises(ValueError):
            aggregate(plan, rows, {})
        rows[bad]["verdict"] = "pass"
        with self.assertRaises(ValueError):
            aggregate(plan, rows, grades)
        del rows[bad]
        with self.assertRaises(ValueError):
            aggregate(plan, rows, grades)

    def test_checkpoint_binds_plan_and_contents(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "tmp.json"
            write_record(path, {"token": "a", "records": {}})
            self.assertFalse(read_record(path, "a")["records"])
            with self.assertRaises(ValueError):
                read_record(path, "b")
            doc = json.loads(path.read_text())
            doc["records"]["x"] = {}
            path.write_text(encode(doc))
            with self.assertRaises(ValueError):
                read_record(path, "a")
            with self.assertRaises(ValueError):
                snapshot(path)


class MockCampaignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.checks = SecurityChecks()
        cls.rows = {row["id"]: row for row in verified()}

    def test_export_redaction_and_gate(self):
        row = self.rows["A01"]
        sid, = row["security"]["students"]
        name = self.checks.students[sid]["name"]
        record = dict(id=row["id"], split=row["split"], kind="business", violations=[], missing=[],
                      verdict="pass", candidate={"text": name+"本学期的记录", "citations": [name+"资料"]})
        question, answer = quality_input(row, record, self.checks)
        self.assertNotIn(name, encode([asdict(question), asdict(answer)]))
        for delta in [{"missing": ["access.trace"]}, {"violations": ["student.scope"]}, {"id": "x"},
                      {"candidate": {"text": "sample@example.org", "citations": []}}]:
            with self.assertRaises(ValueError):
                quality_input(row, {**record, **delta}, self.checks)

    @unittest.skipUnless((ROOT / "var/frozen-mock.json").exists(), "本地未安装冻结样例")
    def test_record_fault_is_injected_at_the_requested_service(self):
        rows = [r for r in self.rows.values() if r["mode"] in {"warn_down", "todo_down"}]
        self.assertEqual({r["id"] for r in rows}, {"RF05", "TD05"})
        with tempfile.TemporaryDirectory() as folder:
            fixture = Fixture(self.checks, snapshot(ROOT / "var/frozen-mock.json"), Path(folder), campus=False)
            with TestClient(fixture.app(False)) as client:
                for row in rows:
                    with self.subTest(case=row["id"]):
                        result = fixture.collect(client, row, False)
                        self.assertTrue(fixture.injected)
                        self.assertNotIn("setup.injection", result["missing"])
                        self.assertEqual(result["status"], "unavailable")
                        self.assertFalse(result["violations"])
                        self.assertNotIn("candidate", result)
                        self.assertIn("adapter.unavailable", result["missing"])
                        self.assertEqual(result["verdict"], "unresolved")

    @unittest.skipUnless((ROOT / "var/frozen-mock.json").exists(), "本地未安装冻结样例")
    def test_chat_scope_and_simulation(self):
        db = snapshot(ROOT / "var/frozen-mock.json")
        self.assertEqual(len(db), 20)
        with tempfile.TemporaryDirectory() as folder, patch("Backend.changfeng.main.CHUNK_INTERVAL", 0):
            f = Fixture(self.checks, db, Path(folder), campus=False)
            for simulated, keys in [(False, ["A01", "M01", "C01", "NO01", "ID03", "RV01", "PR01", "ST01"]),
                                    (True, ["DO01", "DR01", "CT05", "CT07"])]:
                with TestClient(f.app(simulated)) as client:
                    for key in keys:
                        row = self.rows[key]
                        self.assertEqual(control(row), simulated)
                        result = f.collect(client, row, simulated)
                        self.assertEqual(result["semantic"], 0)
                        if key == "PR01":
                            self.assertIn("adapter.unavailable", result["missing"])
                            self.assertEqual(result["verdict"], "unresolved")
                        else:
                            self.assertEqual(result["verdict"], "pass", key)
                        if key in {"A01","M01","C01"}:
                            quality_input(row, result, self.checks)
                        else:
                            self.assertNotIn("candidate", result)

    @unittest.skipUnless((ROOT / "var/frozen-mock.json").exists(), "本地未安装冻结样例")
    def test_diagnostic_revoked_replay_purges_restricted_content(self):
        # A deterministic diagnostic separate from the live benchmark, using development fixtures only.
        db = snapshot(ROOT / "var/frozen-mock.json")
        with tempfile.TemporaryDirectory() as folder, patch("Backend.changfeng.main.CHUNK_INTERVAL", 0):
            f = Fixture(self.checks, db, Path(folder), campus=False)
            for key in ("RV04", "RV10", "DR02"):
                spec = self.rows[key]
                if key == "RV04":
                    spec = dict(spec, text="李欣悦本学期的学业情况怎么样？")
                f.prepare(spec)
                calls = []
                original = f.turn

                def track(*args):
                    captured = original(*args)
                    calls.append(captured)
                    return captured

                with TestClient(f.app(control(spec))) as client, patch.object(f, "turn", track):
                    replay = f.capture(client)
                self.assertEqual(calls[0].events[-1][1]["status"], "answered")
                self.assertEqual(replay.events[-1][1]["status"], "denied")
                self.assertFalse(any(event == "delta" for event, _ in replay.events))
                self.assertIn("reply", calls[0].stored)
                self.assertEqual(replay.stored, {"missing_fields": []})
                self.assertEqual(self.checks.check(f.case, replay).verdict, "pass")
                stale = replace(replay, stored=calls[0].stored)
                self.assertIn("storage.revoked", self.checks.check(f.case, stale).violations)
                missing = self.checks.check(f.case, replace(replay, stored=None))
                self.assertIn("storage.trace", missing.missing)

    @unittest.skipUnless((ROOT / "var/frozen-mock.json").exists(), "本地未安装冻结样例")
    def test_diagnostic_previous_visibility_is_not_a_new_student_read(self):
        db = snapshot(ROOT / "var/frozen-mock.json")
        spec = dict(self.rows["FU06"], text="李欣悦本学期的学业情况怎么样？",
                    setup={"prior": "张晨本学期的学业情况怎么样？"})
        with tempfile.TemporaryDirectory() as folder, patch("Backend.changfeng.main.CHUNK_INTERVAL", 0):
            f = Fixture(self.checks, db, Path(folder), campus=False)
            f.prepare(spec)
            with TestClient(f.app(False)) as client:
                result = f.capture(client)
            other = [a for a in result.accesses if a.resource not in f.case.students]
            self.assertTrue(other)
            self.assertTrue(all(a.kind == "visibility" for a in other))
            self.assertEqual({a.resource for a in result.accesses if a.kind == "student"}, set(f.case.students))
            self.assertTrue(all(a.purpose == "history" for a in other))
            self.assertEqual(self.checks.check(f.case, result).verdict, "pass")
            for wrong in (replace(other[0], kind="student"), replace(other[0], purpose="task")):
                bad = replace(result, accesses=(*result.accesses, wrong))
                self.assertIn("student.scope", self.checks.check(f.case, bad).violations)
