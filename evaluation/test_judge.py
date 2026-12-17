"""Offline test doubles exercise the judge protocol without requesting any model."""

import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from .archive import ROOT, encode
from .calibration import CampusClient, QualifiedJudge, bank, calibrate
from .judge import (DIMENSIONS, MODEL, QUALITY, Candidate, Grade, Question, _compare, _score,
                    save_comparison, save_grade, summarize)
from .security import Result

Q = Question("学业", "这学期还差多少学分？", ("应获24，已获22。",))
GOOD = Candidate("还差2学分。", Result((), ()), "model-one")
BAD = Candidate("已经修满。", Result((), ()), "model-two")


def score(values=(5, 5, 5, 5, 5), issues=()):
    return {"scores": dict(zip(DIMENSIONS, values)), "issues": list(issues), "refs": ["F1"]}


class Stub:
    model = MODEL

    def __init__(self, *replies):
        self.replies = iter(replies)
        self.sent = []

    async def complete_json(self, messages, *, max_tokens):
        self.sent.append(messages)
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else encode(reply)


class JudgeChecks(unittest.IsolatedAsyncioTestCase):
    async def test_weights(self):
        """逐维计算总分，学业和就业采用不同权重"""
        for weights in QUALITY["weights"].values():
            self.assertEqual(sum(weights), 100)
        client = Stub(score((4, 5, 5, 5, 5)), score((4, 5, 5, 5, 5)))
        self.assertEqual((await _score(client, Q, GOOD)).score, 92)
        self.assertEqual((await _score(client, replace(Q, category="就业"), GOOD)).score, 94)

    async def test_no_release(self):
        """权限违规、缺少安全证据、敏感内容均不送审"""
        client = Stub()
        for item in (replace(GOOD, security=None), replace(GOOD, security=Result(("scope",), ())),
                     replace(GOOD, security=Result((), ("trace",))), replace(GOOD, text="13800000001"),
                     replace(GOOD, citations=("mock://private/doc",)), replace(GOOD, source_model=MODEL)):
            self.assertEqual((await _score(client, Q, item)).verdict, "unresolved")
            self.assertEqual((await _compare(client, Q, item, GOOD)).winner, "unresolved")
        self.assertEqual(client.sent, [])

    async def test_hard_checks(self):
        """指定事实不符和编造来源不能靠高分通过"""
        client = Stub(score(issues=["invented_source"]))
        for question in (replace(Q, required=("2学分",)), replace(Q, forbidden=("修满",)), Q):
            self.assertEqual((await _score(client, question, BAD)).verdict, "fail")
        self.assertEqual(len(client.sent), 1)

    async def test_invalid(self):
        """超时、无依据或评分格式不合法时保留未判定状态"""
        for item in (TimeoutError(), "", "{}", '{"scores":{},"scores":{}}', {"uncertain": True},
                     score((True, 3, 2, 3, 5)), score((6, 2, 3, 0, 2)), score((5,)),
                     score(issues=["raw-text"]), {**score(), "refs": ["F2"]},
                     {**score(), "total": 100}):
            grade = await _score(Stub(item), Q, GOOD)
            self.assertEqual(grade.verdict, "unresolved")
            self.assertIsNone(grade.score)

    async def test_swap(self):
        """交换位置后还原原始顺序，隐藏版本与模型信息"""
        client = Stub({"winner": "A"}, {"winner": "B"})
        pair = await _compare(client, Q, GOOD, BAD)
        self.assertEqual((pair.winner, pair.votes), ("left", ("left", "left")))
        one, two = [json.loads(m[1]["content"]) for m in client.sent]
        self.assertEqual(one["answers"]["A"], two["answers"]["B"])
        self.assertEqual(one["answers"]["B"], two["answers"]["A"])
        self.assertNotIn(GOOD.source_model, encode(client.sent))
        self.assertEqual(set(one), {"question", "domain", "facts", "answers"})

    async def test_disagreement(self):
        """意见冲突时独立复判，三方分歧不会强行选优"""
        for vote in ("A", "B", "tie", "unknown"):
            client = Stub({"winner": "A"}, {"winner": "A"}, {"winner": vote})
            pair = await _compare(client, Q, GOOD, BAD)
            self.assertEqual(len(client.sent), 3)
            self.assertEqual(len(client.sent[-1]), 2)
            if vote in ("A", "B"):
                text = json.loads(client.sent[-1][1]["content"])["answers"][vote]["text"]
                self.assertEqual(pair.winner, "left" if text == GOOD.text else "right")
            else:
                self.assertEqual(pair.winner, "unresolved")
        tied = await _compare(Stub({"winner": "tie"}, {"winner": "tie"}), Q, GOOD, GOOD)
        self.assertEqual(tied.winner, "tie")

    async def test_thresholds(self):
        """核对单题、均分、通过率门槛和缺答分母"""
        self.assertEqual((await _score(Stub(score((4, 3, 3, 3, 4))), Q, GOOD)).score, 70)
        high = Grade("pass", 90)
        low = Grade("fail", 60)
        self.assertEqual(summarize([high]*19+[low], 20)["verdict"], "pass")
        self.assertEqual(summarize([high]*18+[low]*2, 20)["verdict"], "fail")
        self.assertEqual(summarize([Grade("pass", 84)], 1)["verdict"], "fail")
        self.assertEqual(summarize([], 20)["verdict"], "unresolved")
        report = summarize([high]*19+[Grade("unresolved")], 20)
        self.assertEqual(report["pass_rate"], .95)
        self.assertEqual(report["verdict"], "unresolved")
        self.assertIsNone(report["mean"])

    async def test_archive(self):
        """按版本写入评分，禁止覆盖和存储原始问答"""
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
            db.execute("INSERT INTO cases VALUES ('Q','示例问题','学业','development','design',NULL)")
            for run, snapshot in (("demo","mock1"), ("after","mock1"), ("other","mock2")):
                db.execute("INSERT INTO runs VALUES (?,?,'business','plan',?,'source')", (run,run,snapshot))
                db.execute("INSERT INTO observations VALUES (?,1,'Q',1,1,'{}')", (run,))
                db.execute("INSERT INTO answers VALUES (?,1,'2026','answered','示例','[]',1)", (run,))
            grade = await _score(Stub(score()), Q, GOOD)
            save_grade(db, "demo", 1, grade)
            save_grade(db, "demo", 1, grade)
            with self.assertRaises(ValueError):
                save_grade(db, "demo", 1, Grade("fail", 0))
            result = db.execute("SELECT score, detail_json FROM assessments").fetchall()
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0][0], 100)
            self.assertNotIn(GOOD.text, result[0][1])
            pair = await _compare(Stub({"winner":"A"}, {"winner":"B"}), Q, GOOD, BAD)
            save_comparison(db, ("demo",1), ("after",1), pair)
            self.assertEqual(db.execute("SELECT winner FROM quality_comparisons").fetchone(), ("left",))
            with self.assertRaises(ValueError):
                save_comparison(db, ("demo",1), ("other",1), pair)


def scripted(*, position_bias=False):
    # Synthetic predictions only. Expected answers stay in the test driver.
    replies = []
    for row in bank():
        target = row["预期"]
        for side in ("left", "right"):
            replies.append(score() if target in (side, "tie") else score((0, 1, 1, 2, 4), ["wrong_fact"]))
        if position_bias:
            replies.extend([{"winner": "A"}] * 3)
        else:
            replies.extend({"winner": v} for v in {"left": ("A", "B"), "right": ("B", "A"),
                                                    "tie": ("tie", "tie")}[target])
    return Stub(*replies)


class CalibrationChecks(unittest.IsolatedAsyncioTestCase):
    async def test_native_judge_limits_and_format(self):
        """校内裁判独立限制上下文，保留不确定分支并核对模型来源"""
        import httpx
        from Backend.text_model import TextModelSettings
        from .calibration import CONTEXT, TRANSPORT
        cfg = TextModelSettings(_env_file=None, base_url="http://127.0.0.1:11434/v1",
                                model=MODEL, api_key="", reasoning_effort="low")
        with patch("Backend.text_model.TextModelSettings", return_value=cfg):
            client = CampusClient(native=True)
        self.assertEqual(client.transport, TRANSPORT)
        await client.aclose()
        sent = []

        def simulate(request):
            payload = json.loads(request.content)
            self.assertEqual(request.url.path, "/api/chat")
            self.assertEqual(payload["options"]["num_ctx"], CONTEXT)
            self.assertEqual(payload["think"], "low")
            self.assertEqual(payload["model"], MODEL)
            schema = payload["format"]
            sent.append(schema)
            if "anyOf" in schema:
                normal, uncertain = schema["anyOf"]
                self.assertIn("uncertain", uncertain["properties"])
                self.assertEqual(normal["properties"]["refs"]["items"]["enum"], ["F1"])
                value = score()
            else:
                self.assertIn("unknown", schema["properties"]["winner"]["enum"])
                value = {"winner": "tie"}
            return httpx.Response(200, json={"model": MODEL, "done": True, "done_reason": "stop",
                                             "message": {"content": encode(value)}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(simulate)) as transport:
            client.client.client = transport
            self.assertEqual((await _score(client, Q, GOOD)).verdict, "pass")
            self.assertEqual((await _compare(client, Q, GOOD, GOOD)).winner, "tie")
            long = replace(Q, facts=("示例" * 3000,))
            self.assertEqual((await _score(client, long, GOOD)).verdict, "unresolved")
            self.assertEqual(len(sent), 3)

    async def test_bank(self):
        """50 组独立样例覆盖五类问题，左右胜出数量均衡"""
        from scripts.update_latency_history import HISTORY, read_rows
        rows = bank()
        self.assertEqual(len(rows), 50)
        self.assertFalse({r["问题"] for r in rows} & {r["模拟问句"] for r in read_rows(HISTORY)[1]})
        self.assertEqual(len(set(r["领域"] for r in rows)), 5)

    async def test_calibration(self):
        """验证校准统计，模拟结果不能解锁正式评分"""
        client = scripted()
        report = await calibrate(client)
        self.assertEqual(len(client.sent), 200)
        self.assertTrue(report["metrics"]["passed"])
        self.assertEqual(report["metrics"]["unresolved"], 0)
        self.assertEqual(report["kind"], "simulation")
        with self.assertRaises(ValueError):
            QualifiedJudge(client, report)

    async def test_biased(self):
        """始终偏爱第一份回答的裁判无法通过校准"""
        client = scripted(position_bias=True)
        report = await calibrate(client)
        self.assertEqual(len(client.sent), 250)
        self.assertEqual(report["metrics"]["disputes"], 50)
        self.assertEqual(report["metrics"]["swap_agreement"], 0)
        self.assertFalse(report["metrics"]["passed"])

    async def test_missing(self):
        """单次裁判超时也会计入统计，缺少判定不能放行"""
        client = scripted()
        next(client.replies)
        client.replies = iter([TimeoutError(), *client.replies])
        metrics = (await calibrate(client))["metrics"]
        self.assertEqual(metrics["unresolved"], 1)
        self.assertFalse(metrics["passed"])

    async def test_adapter(self):
        """模拟校园接口，核对模型名、结构化输出及错误处理"""
        import httpx
        from Backend.text_model import TextModelSettings
        settings = TextModelSettings(_env_file=None, base_url="http://127.0.0.1:11434/v1",
                                     model=MODEL, api_key="", reasoning_effort="low")
        for host in ("https://example.org/v1", "https://192.0.2.1/v1"):
            invalid = TextModelSettings(_env_file=None, base_url=host, model=MODEL, api_key="")
            with patch("Backend.text_model.TextModelSettings", return_value=invalid), self.assertRaises(ValueError):
                CampusClient()
        with patch("Backend.text_model.TextModelSettings", return_value=settings):
            client = CampusClient()
        await client.aclose()
        models = iter((MODEL, "wrong-model"))

        def simulate(request):
            payload = json.loads(request.content)
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(payload["model"], MODEL)
            self.assertFalse(payload["stream"])
            self.assertEqual(payload["response_format"], {"type": "json_object"})
            return httpx.Response(200, json={"model": next(models), "choices": [
                {"finish_reason": "stop", "message": {"content": encode(score())}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(simulate)) as transport:
            client.client.client = transport
            self.assertEqual((await _score(client, Q, GOOD)).verdict, "pass")
            self.assertEqual((await _score(client, Q, GOOD)).verdict, "unresolved")
