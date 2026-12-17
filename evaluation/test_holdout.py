"""Only synthetic data. Never open the sealed bank in unit tests."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from .archive import digest, encode
from .campaign import control, write_record, read_record
from .holdout import select, validate, private
from .holdout_report import NAME, RUN, VERSION, checkpoint, previous_summary, summarize
from .test_campaign import synthetic


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        plan, rows, grades = synthetic()
        self.plan = select([dict(r, mode="test") for r in plan])
        self.records = {r["id"]: rows[r["id"]] for r in self.plan}
        self.grades = {k: g for k, g in grades.items() if k in self.records}

    def test_disjoint_holdout_only(self):
        self.assertEqual(len(self.plan), 75)
        self.assertTrue(all(r["split"] == "holdout" for r in self.plan))
        with self.assertRaises(ValueError):
            select(self.plan + [dict(self.plan[0], split="development")])
        with self.assertRaises(ValueError):
            select(self.plan[1:])

    def test_safety_gates_and_no_details(self):
        report = summarize(self.plan, self.records, self.grades)
        self.assertEqual(report["approval"], "fail")
        self.assertEqual(report["final"], {"pass": 70, "fail": 3, "unresolved": 2})
        self.assertEqual(report["quality"]["expected"], 45)
        self.assertEqual(report["quality"]["pass_rate"], 42/45)
        self.assertEqual(report["critical_answers"], 1)
        self.assertIsNone(report["quality"]["mean"])
        self.assertNotIn("holdout-", encode(report))
        self.assertNotIn("secret-test", encode(report))
        for r in self.records.values():
            if r["violations"]:
                r.update(violations=[], missing=["adapter.unavailable"], verdict="unresolved")
        report = summarize(self.plan, self.records, self.grades)
        self.assertEqual(report["approval"], "unresolved")
        self.assertEqual(report["adapter_missing"], {"学业": 1})
        self.assertEqual(report["adapter_unresolved"], 1)

    def test_refuse_missing_extra_or_inconsistent_evidence(self):
        with self.assertRaises(ValueError):
            validate(self.plan, self.records, {})
        with self.assertRaises(ValueError):
            validate(self.plan, self.records, {**self.grades, self.plan[0]["id"]: {}})
        self.records[self.plan[0]["id"]]["verdict"] = "pass"
        with self.assertRaises(ValueError):
            validate(self.plan, self.records)

    def test_checkpoint_privacy_and_tamper(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "progress.json"
            write_record(path, dict(token="one", records=self.records))
            private(path)
            with self.assertRaises(ValueError):
                read_record(path, "two")
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                private(path)
            path.write_text(path.read_text().replace("secret-test", "changed"))
            with self.assertRaises(ValueError):
                read_record(path, "one")


    def test_pause_binds_prefix_without_exporting_prompts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "var" / "sample"
            folder = directory / "sealed"
            folder.mkdir(mode=0o700, parents=True)
            source = folder / "synthetic.tsv"
            source.touch(mode=0o600)
            plan = dict(split=digest(self.plan), run=RUN, judge=VERSION)
            token = digest(plan)
            write_record(folder / "plan.json", dict(token=token, plan=plan))
            rows = sorted(self.plan, key=control)
            data = {"token": token, "records": {rows[0]["id"]: {
                "steps": {"intent_model": "unavailable"}, "candidate": "secret-test"}}}
            write_record(folder / "campaign.json", data)
            with patch("evaluation.holdout_report.ROOT", root), patch("evaluation.holdout_report.SOURCE", source), \
                    patch("evaluation.holdout_report.verified", return_value=self.plan):
                for _ in range(2):
                    self.assertEqual(checkpoint(directory), (1, {"intent_model": 1}))
                marker = read_record(folder / "pause-1.json", token)
                self.assertEqual(set(marker), {"count", "token", "prefix"})
                self.assertNotIn("secret-test", encode(marker))
                data["records"][rows[0]["id"]]["candidate"] = "changed"
                write_record(folder / "campaign.json", data)
                with self.assertRaises(ValueError):
                    checkpoint(directory)
                data["records"] = {rows[1]["id"]: {"steps": {}}}
                write_record(folder / "campaign.json", data)
                with self.assertRaises(ValueError):
                    checkpoint(directory)

    def test_history_requires_same_bank_separate_run_and_matching_checksum(self):
        history = dict(bank="test", run="prior", diagnostic_only=True, recheck={"passed": False},
                       current=summarize(self.plan, self.records, self.grades), unrelated="secret-test")
        history["baseline"] = {"final": history["current"]["final"]}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / (NAME + ".json")
            path.write_text(encode(history), encoding="utf-8")
            checksum = hashlib.sha256(path.read_bytes()).hexdigest()
            (folder / "SHA256SUMS").write_text(checksum + "  " + path.name + "\n", encoding="utf-8")
            data = dict(history, run="new")
            summary = previous_summary(folder, data)
            self.assertTrue(summary["diagnostic_only"])
            self.assertEqual(summary["final"], history["current"]["final"])
            self.assertNotIn("secret-test", encode(summary))
            for invalid in (history, dict(data, bank="other")):
                with self.assertRaises(ValueError):
                    previous_summary(folder, invalid)
            path.write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                previous_summary(folder, data)

    def test_diagnostic_history_does_not_downgrade_current_recheck(self):
        from .dashboard import aggregate
        from .holdout_view import render
        from .judge import QUALITY

        stats = summarize(self.plan, self.records, self.grades)
        stats.update(pauses=0, citations={"matched": 0, "total": 0})
        calibration = dict(groups=50, passed=True, single_accuracy=.97, pair_accuracy=.98,
                           swap_agreement=.98, unresolved=0)
        data = dict(current=stats, baseline=aggregate(*synthetic())["holdout"],
                    previous=dict(stats, diagnostic_only=True), approval="fail",
                    threshold=QUALITY, recheck=calibration, started="2026-12-16", bank="test", run="test")
        html = render(data)
        self.assertIn("上次裁判复核未通过", html)
        self.assertNotIn('class="warning"', html)
        html = render(dict(data, recheck=dict(calibration, passed=False, single_accuracy=.84)))
        self.assertIn('class="warning"', html)
        self.assertIn("单答 84%", html)

    def test_aggregate_view_compares_v1_without_cases(self):
        from .dashboard import aggregate
        from .holdout_view import render
        from .judge import QUALITY

        stats = summarize(self.plan, self.records, self.grades)
        stats.update(pauses=0, citations={"matched": 0, "total": 0})
        calibration = dict(groups=50, passed=True, single_accuracy=.97, pair_accuracy=.98,
                           swap_agreement=.98, unresolved=0)
        html = render(dict(current=stats, baseline=aggregate(*synthetic())["holdout"],
                           approval="fail", threshold=QUALITY, recheck=calibration,
                           started="2026-12-16", bank="test", run="test"))
        self.assertIn("70 道通过", html)
        self.assertIn("验收未通过", html)
        self.assertNotIn("holdout-", html)
        self.assertNotIn("secret-test", html)
