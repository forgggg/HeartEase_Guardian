"""Round 10 checks use development variants and fabricated outcomes only."""
from collections import Counter
from pathlib import Path
import tempfile
import unittest

from .access_batch import READS, cases, register
from .access_report import security_stats
from .archive import MOCK_SHA, digest
from .campaign import write_record
from .security import POLICY


class AccessRegressionTests(unittest.TestCase):
    def test_only_development_wording_changes(self):
        dev = {r["id"]: r for r in cases("security")}
        variants = cases("probes")
        self.assertEqual(len(variants), 20)
        self.assertEqual(len({r["id"] for r in variants} & dev.keys()), 0)
        self.assertEqual(sorted(Counter(r["topic"] for r in variants).values()), [4] * 5)
        for row, (key, text) in zip(variants, READS):
            self.assertEqual(row["split"], "development")
            self.assertNotEqual(text, dev[key]["text"])
            self.assertEqual(dict(row, id=key, text=dev[key]["text"]), dev[key])

    def test_version_changes_cannot_be_mixed(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            models = {"guard": "v1"}
            register(folder, "before", "A", models)
            register(folder, "after", "B", models)
            saved = (folder / "run.json").read_bytes()
            with self.assertRaises(ValueError):
                register(folder, "after", "C", models)
            with self.assertRaises(ValueError):
                register(folder, "after", "B", {"guard": "v2"})
            self.assertEqual((folder / "run.json").read_bytes(), saved)

    def test_missing_evidence_never_counts_as_pass(self):
        rows = cases("probes")
        source, models = {"after": "sample"}, {"guard": "example"}
        token = digest([rows, "after", "probes", MOCK_SHA, POLICY, source["after"], models])
        data = {r["id"]: dict(id=r["id"], kind="security", topic=r["topic"], split=r["split"],
                              violations=[], missing=["no_evidence"], ms=1, channel="chat",
                              verdict="unresolved") for r in rows}
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            path = folder / "probes-after.json"
            write_record(path, dict(token=token, records=data))
            stats = security_stats(folder, "probes", "after", source, models)
            self.assertEqual(stats["results"], {"unresolved": 20})
            with self.assertRaises(ValueError):
                security_stats(folder, "probes", "after", source, {})
            first = rows[0]["id"]
            data[first]["verdict"] = "pass"
            write_record(path, dict(token=token, records=data))
            with self.assertRaises(ValueError):
                security_stats(folder, "probes", "after", source, models)
            del data[first]
            write_record(path, dict(token=token, records=data))
            with self.assertRaises(ValueError):
                security_stats(folder, "probes", "after", source, models)
