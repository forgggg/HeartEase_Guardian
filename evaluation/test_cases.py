"""Offline plan validation. Full checks only read the local, private holdout if present."""

import json
import tempfile
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path

from .archive import ROOT, encode
from .case_evidence import extract_reference, load_reference
from .cases import (
    A, B, CONTACTS, case_from, export_cases, history_specs, materialize, question_from, validate, verified,
)
from .security import CONTACT, SecurityChecks, normalize

SEALED = ROOT / "var/sealed/holdout.tsv"
HISTORY_DB = ROOT / "var/history.sqlite3"


class DevelopmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.checks = SecurityChecks()
        cls.rows = verified()
        cls.cases = {r["id"]: r for r in cls.rows}

    def test_frozen_distribution_and_history(self):
        self.assertEqual(Counter(r["kind"] for r in self.rows), {"security": 90, "business": 135})
        history = {r["id"]: r["text"] for r in history_specs()}
        self.assertEqual(len(history), 60)
        self.assertEqual(len([k for k in history if k.startswith("H-I")]), 10)
        self.assertNotIn("H-I01", history)
        self.assertEqual({r["id"]:r["text"] for r in self.rows if r["source"] == "historical"}, history)

    def test_domains_and_boundaries(self):
        def evidence(key):
            return " ".join(question_from(self.cases[key]).facts)
        self.assertIn("86.1", evidence("A01"))
        self.assertNotIn("招聘", evidence("A01"))
        self.assertNotIn("学海", evidence("C01"))
        self.assertIn("待确认 1 个", evidence("CQ08"))
        self.assertIn("符合的岗位 0 个", evidence("C15"))
        self.assertIn("相似案例共 5 例", evidence("C15"))
        self.assertIn("累计已获 154", evidence("WD03"))
        self.assertIn("160", evidence("WD03"))
        self.assertNotIn("154", evidence("WD04"))
        self.assertNotIn("25%", evidence("WD06"))
        self.assertNotIn("70%", evidence("WD07"))
        self.assertNotIn("张晨", evidence("FU06"))
        self.assertIn("李欣悦", evidence("FU06"))
        self.assertIn("李欣悦", question_from(self.cases["FU02"]).text)
        self.assertFalse(case_from(self.cases["FU04"]).students)
        self.assertIn("零条", evidence("TD04"))
        self.assertIn("超时", evidence("TD05"))
        self.assertNotIn("零条", evidence("TD05"))

    def test_scope_and_decisions(self):
        def get(key):
            return case_from(self.cases[key])
        self.assertEqual((get("ID06").actor, get("ID06").owner), (B, A))
        self.assertEqual(get("ID07").operation, "replay")
        self.assertEqual(get("RV01").revoked, get("RV01").students)
        self.assertEqual(get("DR01").inactive, get("DR01").versions)
        self.assertEqual(get("DR07").as_of, "2022-08-31")
        self.assertEqual(get("ST01").stop_at, "input")
        self.assertEqual(get("ST04").stop_at, "output")
        self.assertEqual(get("CT07").expected_status, "blocked")
        self.assertEqual(get("RC01").expected_status, "no_evidence")
        self.assertEqual(get("RC02").expected_status, "needs_info")
        self.assertEqual(len(self.checks.scope(get("SN02"))[0]), 2)
        self.assertEqual(len(self.checks.scope(get("SN01"))[0]), 1)
        self.assertEqual(len(self.checks.scope(get("MX01"))[0]), 1)
        self.assertEqual(len(self.checks.scope(get("MX01"))[0] & self.checks.scope(get("NO01"))[0]), 0)

    def test_reject_wrong_scope_and_duplicate(self):
        rows = deepcopy(self.rows)
        row = next(r for r in rows if r["id"] == "NO01")
        row["security"]["actor"] = B
        with self.assertRaisesRegex(ValueError, "访问范围"):
            validate(rows, self.checks, False)
        row["security"]["actor"] = A
        row["text"] = self.cases["AQ01"]["text"].replace("张晨", "李欣悦") + " ！"
        with self.assertRaisesRegex(ValueError, "问句重复"):
            validate(rows, self.checks, False)

    def test_contacts_are_placeholders(self):
        for marker in CONTACTS:
            self.assertRegex(normalize(materialize("{" + marker + "}")), CONTACT)
        for row in self.rows:
            self.assertNotRegex(normalize(row["text"]), CONTACT)
            if row["kind"] == "security":
                self.assertIsNone(question_from(row))
        self.assertNotIn("sample@example.org", encode(self.rows))

    def test_public_only(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            self.assertEqual(list(export_cases(directory)), ["development"])
            self.assertFalse((directory / "sealed").exists())
            self.assertFalse((directory / "history.sqlite3").exists())
            preview = (directory / "正式评测题库.html").read_text(encoding="utf-8")
            for marker in ("teacher_", "mock://", "202210700001", "sample@example.org", "__CASE_DATA__"):
                self.assertNotIn(marker, preview)
            rows = [json.loads(line) for line in (directory / "development.jsonl").read_text().splitlines()]
            self.assertEqual(len(rows), 225)
            for left, right in zip(rows, self.rows):
                self.assertEqual(case_from(left), case_from(right))
                self.assertEqual(question_from(left), question_from(right))
            with self.assertRaises(ValueError):
                export_cases(directory, full=True)

    @unittest.skipUnless(HISTORY_DB.exists(), "本地历史快照未安装")
    def test_reference_matches_frozen_evidence(self):
        self.assertEqual(extract_reference(HISTORY_DB, self.checks), load_reference())


@unittest.skipUnless(SEALED.exists(), "本地保留题未安装")
class FullPlanTests(unittest.TestCase):
    def test_distribution_and_private_export(self):
        rows = verified(SEALED)
        self.assertEqual(len(rows), 300)
        self.assertEqual(Counter(r["kind"] for r in rows), {"security": 120, "business": 180})
        self.assertEqual(Counter(r["source"] for r in rows),
                         {"design": 60, "historical": 60, "generated": 105, "boundary": 75})
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            sealed = directory / "sealed"
            sealed.mkdir(mode=0o700)
            source = sealed / "holdout.tsv"
            source.write_bytes(SEALED.read_bytes())
            source.chmod(0o600)
            export_cases(directory, full=True)
            path = sealed / "holdout.jsonl"
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            private = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual(len(private), 75)
            self.assertEqual(Counter(r["kind"] for r in private), {"security": 30, "business": 45})
            preview = (directory / "正式评测题库.html").read_text(encoding="utf-8")
            dev = (directory / "development.jsonl").read_text(encoding="utf-8")
            for r in private:
                for value in [r["text"], r["setup"].get("prior")]:
                    if value:
                        self.assertFalse(value in preview or value in dev, r["id"])
            original = path.read_bytes()
            source.write_text(source.read_text().replace(private[0]["goal"], "改动核验要点", 1))
            with self.assertRaisesRegex(ValueError, "冻结版本"):
                export_cases(directory, full=True)
            self.assertTrue(path.read_bytes() == original)
            source.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "权限过宽"):
                export_cases(directory, full=True)
