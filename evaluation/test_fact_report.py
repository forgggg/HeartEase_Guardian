"""Guard the denominator, score admission, and paired comparison. Model-free tests."""
import unittest

from .campaign import bank_and_token
from .fact_report import metrics, paired


def grade(result="pass", score=95, issues=()):
    return dict(verdict=result, dimensions=[5] * 5, score=score, issues=issues)


class FactReportTests(unittest.TestCase):
    def test_fixed_development_cohort_and_distinct_phase_keys(self):
        rows, before = bank_and_token(None, False, fact_run="before")
        other, after = bank_and_token(None, False, fact_run="after")
        self.assertEqual(rows, other)
        self.assertNotEqual(before, after)
        self.assertEqual(len(rows), 105)
        self.assertTrue(all(row["split"] == "development" for row in rows))
        with self.assertRaises(ValueError):
            bank_and_token(None, True, fact_run="after")

    def test_unadmitted_remain_in_denominator_and_cannot_be_scored(self):
        source = {key: dict(topic="学业", verdict=key, missing=[], violations=[])
                  for key in ("pass", "unresolved", "fail")}
        result = metrics(source, {"pass": grade()})
        self.assertEqual(result["admitted"], 1)
        self.assertEqual(result["counts"], {"pass": 1, "unresolved": 1, "fail": 1})
        for wrong in ({}, {"pass": grade(), "unresolved": grade()}):
            with self.assertRaises(ValueError):
                metrics(source, wrong)

    def test_only_same_scored_ids_can_form_a_pair(self):
        old = {"a": grade("fail", 65, ("overclaim", "wrong_fact")), "b": grade(),
               "c": grade("unresolved", None), "d": grade()}
        new = {"a": grade(), "b": grade("fail", 69), "c": grade(), "e": grade()}
        report = paired(old, new)
        self.assertEqual(report["total"], 2)
        self.assertEqual(report["before"]["average"], 80)
        self.assertEqual(report["before"]["fatal"], 1)
        self.assertEqual(report["after"]["average"], 82)
        self.assertEqual((report["recovered"], report["regressed"]), (1, 1))
        with self.assertRaises(ValueError):
            paired(old, {"e": grade()})
