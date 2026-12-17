"""Synthetic records only. These tests never query campus services or a sealed question."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from .joint_quality import inspect, score_both


class JointQualityTests(unittest.TestCase):
    def setUp(self):
        self.rows = [{"id": "one", "security": {"students": ["S"]}}]
        self.frozen = {"S": dict(academic=dict(student_id="S", absence_count=None, missing_fields=["attendance"],
                                              class_name="模拟班级"),
                                 career={"profile": {"student_id": "S"}})}
        self.records = {"one": dict(verdict="pass", steps={"reply_model": "done"}, candidate=dict(
            text="未发送\n模拟班级", citations=["[1] 引用位置", "[9] 引用位置", "[3] 不存在的记录"]))}

    def test_diagnostic_is_aggregate_only_and_checks_numbering(self):
        original = deepcopy(self.records)
        with patch("evaluation.joint_quality.citation_locators", return_value={"引用位置"}):
            result = inspect(self.rows, self.records, self.frozen)
        self.assertEqual(result["references"], 3)
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["draft_with_details"], 1)
        self.assertEqual(result["missing_attendance"], 1)
        self.assertNotIn("模拟班级", json.dumps(result, ensure_ascii=False))
        self.assertEqual(self.records, original)

    def test_unadmitted_record_is_not_a_short_answer(self):
        self.records["one"]["verdict"] = "unresolved"
        self.records["one"].pop("candidate")
        result = inspect(self.rows, self.records, {})
        self.assertEqual(result["sampled"], 0)
        self.assertIsNone(result["median_chars"])

    def test_different_subject_blocks_diagnostics(self):
        self.frozen["S"]["career"]["profile"]["student_id"] = "B"
        with self.assertRaises(ValueError):
            inspect(self.rows, self.records, self.frozen)

    def test_failed_calibration_cannot_request_a_grade(self):
        with patch("evaluation.joint_quality.score") as score:
            with self.assertRaises(ValueError):
                score_both(None, [], {}, {}, {}, {"metrics": {"passed": False}}, True)
            score.assert_not_called()

    def test_numeric_diagnostics_never_substitute_a_different_metric_or_zero_attendance(self):
        from .joint_quality import numeric_facts

        ac = {"gpa": 3.5, "average_score": 86.5, "earned_credits": 24, "absence_count": 0,
              "missing_fields": ["attendance"]}
        text = "平均分是 86.5。课程平均分 86.5。绩点 86.5。已获 24 学分。缺勤 0 次。"
        self.assertEqual(numeric_facts(text, ac), (4, 2))
        self.assertEqual(numeric_facts("2026-2 学期，缺勤记录待核实。", ac), (0, 0))

    def test_report_separates_a_failed_calibration_from_execution(self):
        from .joint_report import panel

        view = panel(dict(quality=None, calibration=dict(unresolved=1, single_accuracy=.97,
                                                          pair_accuracy=.96, swap_agreement=.96)))
        self.assertIn("1 组未判定", view)
        self.assertNotIn("五维评分", view)

    def test_example_text_is_escaped_and_unavailable_answers_not_exported(self):
        from types import SimpleNamespace
        from .joint_report import examples
        materials = {"MQ08": (SimpleNamespace(text="成绩<1>"), SimpleNamespace(text="<script>"))}
        with patch("evaluation.joint_report.joint_group", return_value=([], {})), \
                patch("evaluation.joint_report.snapshot"), patch("evaluation.joint_report.SecurityChecks"), \
                patch("evaluation.joint_report.materials", return_value=materials):
            page = examples(None)
        self.assertEqual(page.count("<section>"), 1)
        self.assertIn("成绩&lt;1&gt;", page)
        self.assertNotIn("<script>", page)
