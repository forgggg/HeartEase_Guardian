"""Local archive integrity only. No chat/LLM requests or quality evaluation."""

import csv
import json
import sqlite3
import unittest
from contextlib import closing
from tempfile import TemporaryDirectory
from pathlib import Path

from .archive import ROOT, final_message, put
from .report import export, summaries

HISTORY_DB = ROOT / "var" / "history.sqlite3"


class ImportChecks(unittest.TestCase):
    def test_repeated_import_and_transaction_rollback(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
            with db:
                for _ in range(2):
                    put(db, "cases", "A", "示例", "学业", "development", "historical", None)
            with self.assertRaises(ValueError), db:
                put(db, "cases", "B", "示例二", "学业", "development", "historical", None)
                put(db, "cases", "A", "冲突", "学业", "development", "historical", None)
            self.assertEqual(db.execute("SELECT case_id,question FROM cases").fetchall(), [("A", "示例")])

    def test_revise_is_a_notice(self):
        done = dict(request_id="r", status="revise", notice="提示")
        raw = dict(id="r", body="提示", events=[dict(event="done", data=done)])
        self.assertEqual(final_message(raw, dict(status="revise", delta=0, cites=0)), ("提示", []))

    def test_inconsistent_stream_is_rejected(self):
        done = dict(request_id="r", status="answered", reply=dict(text="完整"))
        raw = dict(id="r", body="完整", events=[
            dict(event="delta", data=dict(text="完")), dict(event="done", data=done)])
        with self.assertRaises(ValueError):
            final_message(raw, dict(status="answered", delta=1, cites=0))


@unittest.skipUnless(HISTORY_DB.is_file(), "该工作区没有本地 Mock 归档")
class HistoryChecks(unittest.TestCase):
    def test_local_archive(self):
        with closing(sqlite3.connect(HISTORY_DB.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            counts = dict(db.execute("SELECT batch,count(*) FROM first_answers GROUP BY batch"))
            self.assertTrue(counts)
            self.assertEqual(set(counts.values()), {50})
            self.assertEqual(db.execute("""
                SELECT count(*) FROM first_answers a JOIN cases USING(case_id)
                LEFT JOIN evidence e USING(case_id,mock_sha256)
                WHERE e.facts_json IS NULL OR dataset!='development'
            """).fetchone(), (0,))
            if {"第五批", "第六批"} <= counts.keys():
                self.assertEqual(db.execute("""
                    SELECT count(*),sum(a.body=b.body) FROM first_answers a
                    JOIN first_answers b USING(case_id,mock_sha256)
                    WHERE a.batch='第五批' AND b.batch='第六批'
                """).fetchone(), (50, 24))
            with TemporaryDirectory() as tmp:
                export(db, Path(tmp))
                obj = json.loads((Path(tmp) / "历史指标.json").read_text(encoding="utf-8"))
                self.assertEqual(obj["汇总"], list(summaries(db)))
                self.assertEqual(len(obj["明细"]), db.execute("SELECT count(*) FROM observations").fetchone()[0])
                with (Path(tmp) / "历史指标.csv").open(encoding="utf-8-sig") as f:
                    rows = list(csv.DictReader(f))
                self.assertEqual(rows, [{k: str(v) for k, v in row.items()} for row in obj["汇总"]])
                for item in obj["明细"]:
                    self.assertEqual(set(item), {"批次","场景","序号","题号","重复序号","历史核验通过","耗时毫秒"})
