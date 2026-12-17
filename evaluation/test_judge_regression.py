"""Offline checks for the ninth pass. No campus endpoint or sealed test data."""
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from .archive import digest
from .calibration import bank, calibrate
from .judge import Question, _compare, _score
from .report import archived_file
from .judge_regression import compare_calibration, differences, evaluate
from .retrospective import read_calibration
from .test_judge import GOOD, BAD, Q, Stub, score, scripted


class JudgeRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_evidence_precedes_answers_and_order_preserves_fact_ids(self):
        client = Stub(score(), {"winner": "B"}, {"winner": "A"})
        q = Question("学业", "两人各有多少学分？", tuple(f"第{i}条" for i in range(1, 12)))
        await _score(client, q, GOOD)
        await _compare(client, q, BAD, GOOD)
        for prompt in client.sent:
            body = json.loads(prompt[-1]["content"])
            self.assertEqual(list(body), ["question", "domain", "facts", "answers"])
            self.assertEqual(list(body["facts"].values()), list(q.facts))
            self.assertEqual(list(body["facts"]), [f"F{i}" for i in range(1, 12)])
            self.assertNotIn("预期", prompt[-1]["content"])

    async def test_unknown_is_never_a_tie_or_automatic_revote(self):
        for value, reason in (
            ({"winner": "unknown"}, "insufficient_evidence"),
            ({"winner": "left"}, "invalid_comparison"),
            ({"winner": "A", "extra": 1}, "invalid_comparison"),
            (TimeoutError(), "judge_unavailable"), ("not JSON", "invalid_json"),
            ('{"winner":"A","winner":"B"}', "invalid_response"),
        ):
            client = Stub({"winner": "A"}, value)
            result = await _compare(client, Q, GOOD, BAD)
            self.assertEqual((result.winner, result.votes, result.reason), ("unresolved", ("left",), reason))
            self.assertEqual(len(client.sent), 2)

    async def test_abstention_and_malformed_single_are_distinct(self):
        for value, issue in (({"uncertain": True}, "insufficient_evidence"),
                             ({"uncertain": 1}, "invalid_result"), ("{", "invalid_json"),
                             (TimeoutError(), "judge_unavailable")):
            grade = await _score(Stub(value), Q, GOOD)
            self.assertEqual(grade.verdict, "unresolved")
            self.assertIn(issue, grade.issues)
            self.assertIsNone(grade.score)

    async def test_all_differences_are_counted_including_new_ones(self):
        old = await calibrate(scripted())
        new = deepcopy(old)
        self.assertFalse(differences(old))
        old["results"][0]["comparison"]["votes"] = ["left", "right", "left"]
        new["results"][1]["comparison"]["winner"] = "unresolved"
        old["results"][2]["right"]["verdict"] = "unresolved"
        new["results"][2]["right"]["verdict"] = "unresolved"
        diff = compare_calibration(old, new)
        self.assertEqual((diff["recovered"], diff["persistent"], diff["added"]), (1, 1, 1))
        self.assertNotIn(bank()[0]["问题"], json.dumps(diff, ensure_ascii=False))

    async def test_incompatible_prior_report_does_not_grant_access(self):
        report = await calibrate(scripted())
        report.update(kind="campus", policy="legacy")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ("裁判校准-" + digest(report)[:16] + ".json")
            path.write_text(json.dumps(report))
            with self.assertRaises(ValueError):
                read_calibration(path)

    async def test_failed_gate_never_opens_candidate_records(self):
        report = await calibrate(scripted(position_bias=True))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "var" / "test"
            folder.mkdir(parents=True)
            (folder / "裁判校准-test.json").touch()
            with patch("evaluation.judge_regression.ROOT", Path(tmp)), \
                    patch("evaluation.judge_regression.read_calibration", return_value=report), \
                    patch("evaluation.judge_regression.previous_calibration", return_value=report), \
                    patch("evaluation.judge_regression.joint_group") as read, \
                    patch("evaluation.judge_regression.score_both") as grade:
                self.assertIsNone(evaluate(folder, campus=True)["quality"])
                read.assert_not_called()
                grade.assert_not_called()

    async def test_calibration_failure_stays_visible_in_offline_report(self):
        from .judge_view import render
        old = await calibrate(scripted())
        new = await calibrate(scripted(position_bias=True))
        html = render(dict(comparison=compare_calibration(old, new), quality=None), old, new)
        self.assertIn("校准未通过", html)
        self.assertIn("回答质量复评暂缓", html)
        self.assertNotIn("配对均分", html)

    def test_passing_answers_can_still_have_omissions(self):
        from .judge_view import quality_panel
        phase = dict(counts={"pass": 35}, issues={"incomplete": 2}, fatal=0)
        pair = dict(total=35, before={"average": 97, "dimensions": {"coverage": 5}},
                    after={"average": 98, "dimensions": {"coverage": 4.9}})
        html = quality_panel(dict(before=phase, after=phase, paired=pair))
        self.assertIn("2 份有遗漏", html)
        self.assertIn("5.00 → 4.90", html)
        self.assertIn("35 / 35", html)

    def test_changed_historical_capture_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "SHA256SUMS").write_text("0" * 64 + "  after.json\n")
            (folder / "after.json").write_text("{}")
            with self.assertRaises(ValueError):
                archived_file(folder, "after.json")
