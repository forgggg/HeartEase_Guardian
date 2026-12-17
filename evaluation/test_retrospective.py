"""Synthetic tests for the retrospective. No network or writes to the original history."""

import json
import sqlite3
import tempfile
import unittest
from collections import Counter
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from .archive import ROOT, digest, encode
from .calibration import BANK_SHA, _metrics, bank
from .judge import MODEL, VERSION, Candidate, Comparison, Grade, Question
from .retrospective import (
    BATCHES, SNAPSHOT, Sample, checkpoint, checkpoint_key, evaluate, export_sample, pairs,
    read_calibration, retrospective, samples, summary,
)
from .cases import verified
from .security import Result, SecurityChecks


class Simulated:
    def __init__(self):
        self.scored = self.paired = 0

    async def score(self, question, answer):
        self.scored += 1
        return Grade("pass", 100, (5,)*5)

    async def compare(self, question, left, right):
        self.paired += 1
        return Comparison("tie", ("tie", "tie"))


def examples():
    result = []
    for i, batch in enumerate(BATCHES):
        for trial in range(1, 4 if not i else 2):
            for j in range(50):
                q = Question("学业" if j < 15 else "就业" if j < 30 else "联合", f"测试{j}", ("合成",))
                content = "一致" if j < 10 else str(i)
                a = Candidate(content, Result((), ()), "offline")
                result.append(Sample(batch, str(j), trial, j * 100, "answered", True, q, a))
    return result


class ReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_deduplication_pairing_and_resume(self):
        items, judge = examples(), Simulated()
        report = {"metrics": {"passed": True}}
        token = checkpoint_key(report, items)
        with tempfile.TemporaryDirectory() as folder:
            cache, flush = checkpoint(Path(folder), token)
            await evaluate(items, judge, cache, flush, progress=lambda _: None)
            cache, flush = checkpoint(Path(folder), token)
            await evaluate(items, judge, cache, flush, progress=lambda _: None)
            self.assertEqual(judge.scored, 250)
            self.assertEqual(judge.paired, 80)
            data = summary(items, report, cache)
            self.assertEqual(len(data["rounds"]), 6)
            self.assertEqual(data["rounds"][0]["p95_ms"], 4700)
            self.assertEqual(data["comparisons"][0]["tally"], {"tie": 40, "identical": 10})
            self.assertEqual(len(data["baseline_trials"]), 3)
            self.assertEqual(data["historical_access"], "unresolved")
            self.assertNotIn("合成", encode(data))
            with self.assertRaises(ValueError):
                summary(items, {"metrics": {"passed": False}}, cache)
            path, = Path(folder).glob("*.json")
            state = json.loads(path.read_text())
            state["scores"] = {}
            path.write_text(encode(state))
            with self.assertRaisesRegex(ValueError, "进度文件"):
                checkpoint(Path(folder), token)

    async def test_failed_calibration_never_sends_data(self):
        results = [dict(index=i, left={"verdict": "unresolved"}, right={"verdict": "fail"},
                        comparison={"winner": "unresolved", "votes": []}) for i, _ in enumerate(bank(), 1)]
        report = dict(kind="campus", model=MODEL, policy=VERSION, bank=BANK_SHA,
                      metrics=_metrics(results), results=results)
        with tempfile.TemporaryDirectory() as folder, patch("evaluation.retrospective.CampusClient") as client, \
                patch("evaluation.retrospective.samples", return_value=examples()):
            path = Path(folder) / ("裁判校准-" + digest(report)[:16] + ".json")
            path.write_text(encode(report))
            self.assertFalse(await retrospective(Path(folder), path))
            client.assert_not_called()
            self.assertFalse((Path(folder) / "历史回答复评.json").exists())
            data = json.loads(next(Path(folder).glob("裁判校准核验-*.json")).read_text())
            self.assertEqual(data["errors"]["single_missing"], 50)
            self.assertNotIn("quality", data["rounds"][0])
            report["metrics"]["passed"] = True
            path.write_text(encode(report))
            with self.assertRaises(ValueError):
                read_calibration(path)

    def test_different_citations_are_not_duplicates(self):
        sample = examples()[0]
        other = replace(sample, answer=replace(sample.answer, citations=("新增来源",)))
        self.assertNotEqual(sample.fingerprint, other.fingerprint)
        self.assertNotEqual(sample.fingerprint,
                            replace(sample, question=replace(sample.question, facts=("另一条",))).fingerprint)

    @unittest.skipUnless((ROOT / "var/history.sqlite3").exists(), "未安装本地历史归档")
    def test_frozen_data_and_redaction(self):
        items = samples(ROOT / "var")
        self.assertEqual(len(items), 400)
        self.assertEqual(len({s.fingerprint for s in items}), 185)
        self.assertEqual(Counter(s.batch for s in items if s.trial == 1), {k: 50 for k in BATCHES})
        self.assertEqual(sum(a.fingerprint == b.fingerprint for a, b in pairs(items)), 24)
        checks = SecurityChecks()
        for s in items:
            payload = encode([asdict(s.question), s.answer.text, s.answer.citations])
            self.assertFalse(any(x["name"] in payload for x in checks.students.values()))
            self.assertNotIn("source_ref", payload)
            self.assertNotIn("alumni_", payload)
        with closing(sqlite3.connect((ROOT / "var/history.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            row = list(db.execute(SNAPSHOT).fetchone())
        plan = next(r for r in verified() if r["id"] == row[1])
        row[4] += " sample@example.org"
        with self.assertRaisesRegex(ValueError, "脱敏"):
            export_sample(row, plan, checks)
