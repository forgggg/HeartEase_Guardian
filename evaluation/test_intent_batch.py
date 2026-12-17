"""No model calls. Check that the routing report cannot silently drop or double-count a trial."""
import unittest

from Backend.intent.models import IntentResult, IntentTask

from .intent_batch import ACADEMIC, CAREER, cohort, score
from .intent_report import metrics


class IntentBatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = {row["id"]: row for row in cohort()}

    def test_unexpected_target_subject_or_period_fails(self):
        row = self.rows["M01"]
        academic = IntentTask(id="t1", intent=ACADEMIC, target="xuehai",
                              known_fields={"student_name": "张晨", "time_range": "本学期"})
        job = IntentTask(id="t2", intent=CAREER, target="pengcheng", known_fields={"student_name": "张晨"})
        result = IntentResult(status="matched", path="rules", tasks=[academic, job])
        self.assertEqual(score(row, result), [])
        job.known_fields["student_name"] = "李欣悦"
        self.assertIn("subject", score(row, result))
        result.tasks.pop()
        academic.known_fields["time_range"] = "上学期"
        self.assertCountEqual(score(row, result), ["time", "domains"])

    def test_missing_trial_and_duplicate_trial_cannot_pass(self):
        rows = [{"id": "a", "topic": "学业"}]
        items = [dict(id="a", trial=i, ms=20, errors=[], signature="x", calls=[]) for i in range(1, 4)]
        self.assertEqual(metrics(items, rows)["correct"], 1)
        items[2].update(errors=["subject"], signature="y")
        result = metrics(items, rows)
        self.assertEqual((result["stable"], result["correct"]), (0, 0))
        for incomplete in (items[:2], [items[0], items[1], items[1]]):
            with self.assertRaises(ValueError):
                metrics(incomplete, rows)
