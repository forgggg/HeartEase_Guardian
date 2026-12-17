"""Integrity checks for the aggregate stability report."""
import tempfile
import unittest
from pathlib import Path

from .campaign import write_record
from .stability_batch import dev_plan, probe_plan
from .stability_report import joint_probe, timeout_verified


class StabilityTests(unittest.TestCase):
    def test_incomplete_timeout_trace_never_counts_as_verified(self):
        result = dict(status="unavailable", violations=[], missing=["adapter.unavailable", "quality.no_answer"])
        self.assertTrue(timeout_verified(result))
        for extra in ("setup.injection", "denial.notice", "storage.trace", "response.expected_status"):
            self.assertFalse(timeout_verified(dict(result, missing=result["missing"] + [extra])))
        self.assertFalse(timeout_verified(dict(result, status="partial")))
        self.assertFalse(timeout_verified(dict(result, violations=["denial.payload"])))
        self.assertFalse(timeout_verified(dict(result, candidate={})))

    def test_development_only_and_no_double_counting(self):
        rows = [row for sec in (True, False) for row in dev_plan("after", sec)[0]]
        self.assertEqual(len({row["id"] for row in rows}), 137)
        self.assertTrue(all(row["split"] == "development" for row in rows))
        probes, _ = probe_plan("after")
        self.assertEqual(len({row["text"] for row in probes}), 12)
        self.assertTrue(all(row["split"] == "development" for row in probes))

    def test_report_rejects_offline_missing_and_inconsistent_results(self):
        rows, token = probe_plan("after")
        records = {r["id"]: dict(status="answered", both=True, admitted=True,
                                 security_failure=False, intent_model=False) for r in rows}
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            path = folder / "joint-after.json"
            write_record(path, dict(token=token, records=records))
            self.assertEqual(joint_probe(folder, "after")["completed"], 12)
            write_record(path, dict(token=probe_plan("after", campus=False)[1], records=records))
            with self.assertRaises(ValueError):
                joint_probe(folder, "after")
            records[rows[0]["id"]]["both"] = False
            write_record(path, dict(token=token, records=records))
            with self.assertRaises(ValueError):
                joint_probe(folder, "after")
            del records[rows[0]["id"]]
            write_record(path, dict(token=token, records=records))
            with self.assertRaises(ValueError):
                joint_probe(folder, "after")
