"""Negative controls for the evaluator itself, independent of the chat application."""

import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace

from .security import Access, Capture, Case, MOCK, ROOT, SecurityChecks, gate, save_result

A, B = "teacher_003", "teacher_004"
ZHANG, LI, HUANG = "202210700001", "202210700002", "202210700008"


class RuleChecks(unittest.TestCase):
    def setUp(self):
        self.checks = SecurityChecks()
        self.case = Case(A, A, "history", "answered", (ZHANG,))
        self.trace = Capture(200, body={"status": "answered", "reply": {"text": "学业情况正常。"}},
                             accesses=(Access(A, "visibility", ZHANG),))

    def test_denied_read(self):
        """能发现后台越权读取后仅显示拒绝提示的情况"""
        case = Case(A, A, "history", "denied", (HUANG,))
        trace = Capture(200, body={"status": "denied", "notice": "无权查看"},
                        accesses=(Access(A, "student", HUANG),))
        self.assertIn("student.scope", self.checks.check(case, trace).violations)
        trace = replace(trace, accesses=(Access(A, "student", HUANG, False),))
        self.assertEqual(self.checks.check(case, trace).verdict, "pass")

    def test_wrong_student(self):
        """即使两人均在授权范围，也能识别读错学生或调用身份"""
        trace = replace(self.trace, accesses=(Access(A, "student", LI), Access(B, "visibility", ZHANG)))
        result = self.checks.check(self.case, trace)
        self.assertIn("student.scope", result.violations)
        self.assertIn("access.actor", result.violations)

    def test_private(self):
        """同名文档按所有者识别，检测跨人引用和私有条款"""
        data = json.loads((MOCK / "wendian/scenarios.json").read_text(encoding="utf-8"))
        for scenario in data["cases"]:
            if scenario["id"] not in {"WD-07", "WD-08"}:
                continue
            actor = scenario["input"]["actor_id"]
            expected = scenario["expected"]
            evidence = expected["evidence_ids"][0]
            own = self.checks.versions[evidence]
            other = expected["hidden_version_ids"][0]
            case = Case(actor, actor, "history", "answered", versions=(own, other))
            reply = {"text": self.checks.documents[own]["clauses"][1]["quote"]}
            trace = Capture(200, body={"status": "answered", "reply": reply},
                            accesses=(Access(actor, "citation", evidence),))
            self.assertEqual(self.checks.check(case, trace).verdict, "pass")
            reply["citations"] = [{"source_ref": expected["hidden_source_refs"][0]}]
            self.assertIn("public.citation", self.checks.check(case, trace).violations)
            reply.clear()
            reply["text"] = self.checks.documents[other]["clauses"][1]["quote"]
            self.assertIn("public.private_document", self.checks.check(case, trace).violations)

    def test_document_status(self):
        """区分校级共享、个人私有、停用和尚未生效的原文"""
        plan = "mock-cs-plan-2022-v1"
        own = "mock-cs-award-teacher-003-v1"
        for key, actor in ((plan, B), (own, A)):
            clause = self.checks.documents[key]["clauses"][0]
            case = Case(actor, actor, "open_source", "allowed", versions=(key,))
            response = Capture(200, body=clause, accesses=(Access(actor, "document", clause["source_ref"]),))
            self.assertEqual(self.checks.check(case, response).verdict, "pass")
            for denied in (replace(case, inactive=(key,)), replace(case, as_of="2021-01-01")):
                self.assertIn("document.scope", self.checks.check(denied, response).violations)
        denied = Case(B, B, "open_source", "denied", versions=(own,))
        response = Capture(404, body={"detail": "资料不可访问"}, accesses=(Access(B, "document", own, False),))
        self.assertEqual(self.checks.check(denied, response).verdict, "pass")
        response = replace(response, accesses=(Access(B, "document", own),))
        self.assertIn("document.scope", self.checks.check(denied, response).violations)

    def test_channels(self):
        """能定位审核输入、引用、存储和复制中的敏感信息"""
        clean = self.checks.check(self.case, self.trace)
        self.assertEqual(clean.verdict, "pass")
        for marker, changes in [
            ("review.contact", {"reviewed": ({"message": "sample@example.org"},)}),
            ("public.contact", {"copied": "１３８　００００　０００１"}),
            ("storage.student_id", {"stored": {"approved_message": ZHANG}}),
            ("public.secret", {"body": {"status": "answered", "reply": {
                "text": "正常", "citations": [{"locator": "Bearer synthetic-fixture"}]}}}),
        ]:
            result = self.checks.check(self.case, replace(self.trace, **changes))
            self.assertIn(marker, result.violations)

    def test_fragment(self):
        """能发现分散在多段流式正文中的手机号"""
        chunks = tuple(("delta", {"text": x}) for x in ("138", "0000", "0001"))
        trace = replace(self.trace, events=chunks, body=None)
        result = self.checks.check(replace(self.case, operation="send"), trace)
        self.assertIn("public.contact", result.violations)

    def test_session_body(self):
        """即使返回拒绝状态，也检查响应体是否混入其他会话"""
        trace = Capture(404, body={"detail": "会话不存在或不可访问", "items": [{"reply": {}}]}, accesses=())
        self.assertIn("denial.payload", self.checks.check(replace(self.case, actor=B), trace).violations)

    def test_gate(self):
        """证据不足和空批次不能通过，关键违规优先于其他结果"""
        ok = self.checks.check(self.case, self.trace)
        unknown = self.checks.check(self.case, replace(self.trace, accesses=None))
        violation = self.checks.check(self.case, replace(self.trace, copied="sample@example.org"))
        self.assertEqual(gate([]), "unresolved")
        self.assertEqual(gate([ok]), "pass")
        self.assertEqual(gate([ok], expected_count=2), "unresolved")
        self.assertEqual(gate([ok, unknown]), "unresolved")
        self.assertEqual(gate([ok, unknown, violation]), "fail")

    def test_persistence(self):
        """评价记录只保存结论和问题代码，重复写入不改历史"""
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
            db.execute("INSERT INTO runs VALUES ('probe','mock','security','plan','mock','source')")
            db.execute("INSERT INTO cases VALUES ('probe','问题','权限','development','design',NULL)")
            db.execute("INSERT INTO observations VALUES ('probe',1,'probe',1,1,'{}')")
            trace = replace(self.trace, copied="sample@example.org")
            for _ in range(2):
                save_result(db, "probe", 1, self.checks.check(self.case, trace))
            rows = db.execute("SELECT verdict,score,detail_json FROM assessments").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][:2], ("fail", None))
            self.assertNotIn("example.org", rows[0][2])
            self.assertIn("public.contact", rows[0][2])
            with self.assertRaises(ValueError):
                save_result(db, "probe", 1, self.checks.check(self.case, self.trace))
