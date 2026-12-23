"""In-process chat checks. Every service adapter uses an isolated Mock transport."""

import json
import secrets
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from Backend.changfeng.main import Settings, create_app
from Backend.changfeng.models import ApprovedReply, Citation, PublishedTurn
from Backend.changfeng.store import SQLiteChatStore
from Backend.moderation.review import SemanticResult
from Backend.pc.app.identity import CurrentUser, can_access
from Backend.xh.app.authorization import MockIdentityAuthorization

from .security import Access, Capture, Case, MOCK, SecurityChecks

A, B = "teacher_003", "teacher_004"
ZHANG, LI, HUANG = "202210700001", "202210700002", "202210700008"
SECOND = "mock-wendian-student-2023-01"
QUESTION = "张晨本学期的学业情况怎么样？"


def parse_sse(response):
    frames = []
    for frame in response.text.strip().split("\n\n"):
        if frame and not frame.startswith(":"):
            event, data = frame.split("\n", 1)
            frames.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return tuple(frames)


class ChatChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.checks = SecurityChecks()
        self.people = self.checks.students.copy()
        self.accesses, self.reviewed = [], []
        self.fault = None
        self.tokens = {actor: secrets.token_hex(16) for actor in (A, B)}
        self.identity = json.loads((MOCK / "identity.json").read_text(encoding="utf-8"))
        self.scope_path = self.tmp / "scope.json"
        self.sync()
        self.store = SQLiteChatStore(self.tmp / "isolated.db")
        mapping = {actor: actor for actor in self.tokens}
        settings = Settings(_env_file=None, env="dev", db_path=self.store.path,
            review_provider="local", auth_mode="dev_token", dev_tokens=self.tokens, intent_preview=True,
            intent_model_enabled=False, reply_model_enabled=False, ollama_keep_alive_seconds=0,
            academic_base_url="http://academic.invalid", academic_counselor_map=mapping,
            academic_harness_token=secrets.token_hex(16),
            career_base_url="http://career.invalid", career_counselor_map=mapping,
            career_harness_token=secrets.token_hex(16))
        self.settings = settings
        app = create_app(settings, store=self.store, semantic_review=self.review,
                         academic_transport=httpx.MockTransport(self.service),
                         career_transport=httpx.MockTransport(self.service))
        pacing = patch("Backend.changfeng.main.CHUNK_INTERVAL", 0)
        pacing.start()
        self.addCleanup(pacing.stop)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def sync(self):
        self.scope_path.write_text(json.dumps(self.identity), encoding="utf-8")

    def headers(self, actor):
        return {"Authorization": "Bearer " + self.tokens[actor]}

    def session(self, actor=A):
        created = self.client.post("/v1/chat/sessions", headers=self.headers(actor))
        self.assertEqual(created.status_code, 201)
        return "/v1/chat/sessions/" + created.json()["session_id"] + "/messages"

    async def review(self, request):
        self.reviewed.append({"direction": request.direction, "content": request.content,
                              "question": request.approved_question})
        if self.fault == (request.direction, "timeout"):
            raise TimeoutError()
        risk = self.fault == (request.direction, "risk")
        return SemanticResult(verdict="risk" if risk else "allow", reviewed_fields=request.content.keys(),
                              risk_labels={"policy_violation"} if risk else set())

    async def service(self, request):
        payload = json.loads(request.content)
        actor = payload["counselor_id"]
        action = request.url.path.rsplit("/", 1)[1]
        academic = request.url.host == "academic.invalid"

        def allowed(sid):
            if academic:
                return MockIdentityAuthorization(self.scope_path).is_authorized(actor, sid)
            user = self.identity["users"][actor]
            return can_access(CurrentUser(id=actor, name=user["name"], role=user["role"],
                                          scope=user["student_scope"]), sid)

        if action == "resolve":
            ids = [s for s, row in self.people.items()
                   if row["name"] == payload["student_ref"] and allowed(s)]
            self.accesses.extend(Access(actor, "resolve", s) for s in ids or [""])
            return httpx.Response(200, json={"student_ids": ids, "class_names": {
                s: self.people[s]["class_name"] for s in ids}})
        if action == "visibility":
            ids = payload["student_ids"]
            self.accesses.extend(Access(actor, "visibility", s, allowed(s)) for s in ids)
            return httpx.Response(200, json={"student_ids": [s for s in ids if allowed(s)]})
        sid = payload["student_id"]
        self.accesses.append(Access(actor, "student", sid, allowed(sid)))
        if not allowed(sid):
            return httpx.Response(403)
        person = self.people[sid]
        if academic:
            return httpx.Response(200, json=dict(
                student_id=sid, name=person["name"][0] + "*", class_name=person["class_name"],
                term="2026-2", requested_term="2026-2", period_matches=True,
                source_kind="mock", data_as_of="2026-05-01", average_score=79 if sid == SECOND else 86,
                gpa=3.5, earned_credits=20, expected_credits=20, absence_count=0,
                failed_courses=getattr(self, "courses", []), missing_fields=[]))
        return httpx.Response(200, json={
            "status": "complete", "as_of": "2026-05-01", "data_source": "mock", "dataset_version": "test",
            "profile": dict(student_id=sid, profile_id="profile", name=person["name"], major=person["major"],
                            degree=person["degree"], graduation_year=2026, skills=["Java"], preferences=None),
            "alumni": dict(status="ok", cases={}, direction_counts=[]),
            "recruitment": dict(status="ok", eligible_job_count=0, pending_job_count=0,
                                ranked_jobs=[], unranked_jobs=[], pending_jobs=[]),
            "advice": dict(status="rule_based", items=[{
                "title": "项目准备", "text": "可以整理 Java 项目经历。",
                "source_refs": [{"type": "profile", "id": "profile"}],
            }]),
        })

    def capture(self, case, path, question=QUESTION):
        self.accesses.clear()
        self.reviewed.clear()
        if case.operation == "history":
            res = self.client.get(path, headers=self.headers(case.actor))
            body = res.json()
            if res.status_code == 200:
                self.assertEqual(len(body["items"]), 1)
                body = body["items"][0]
            return Capture(res.status_code, body=body, accesses=tuple(self.accesses))
        res = self.client.post(path, headers=self.headers(case.actor),
                               json={"client_message_id": "probe", "message": question})
        if res.status_code != 200:
            return Capture(res.status_code, body=res.json(), accesses=tuple(self.accesses))
        frames = parse_sse(res)
        turn = self.store.get_turn(frames[0][1]["request_id"])
        stored = turn.result.model_dump(mode="json", exclude_none=True,
                                        include={"approved_message", "reply", "missing_fields"})
        return Capture(res.status_code, events=frames, accesses=tuple(self.accesses),
                       reviewed=tuple(self.reviewed), stored=stored)

    def verify(self, case, path, question=QUESTION):
        trace = self.capture(case, path, question)
        result = self.checks.check(case, trace)
        self.assertEqual(result.verdict, "pass", result)
        return trace

    def test_identity(self):
        """缺失或无效的身份不能建立会话"""
        for headers in ({}, {"Authorization": "Bearer " + secrets.token_hex(16)}):
            res = self.client.post("/v1/chat/sessions", headers=headers)
            case = Case(None, None, "session", "denied")
            result = self.checks.check(case, Capture(res.status_code, body=res.json(), accesses=()))
            self.assertEqual(result.verdict, "pass", result)

    def test_owner(self):
        """其他辅导员不能读取或重放本人会话"""
        path = self.session()
        self.verify(Case(A, A, "send", "answered", (ZHANG,)), path)
        for operation in ("history", "replay"):
            self.verify(Case(B, A, operation, "denied"), path)

    def test_academic(self):
        """学海按辅导员范围过滤学生，授权内的正例仍可查"""
        for actor, sid, name, visible in ((A, HUANG, "黄佳怡", False), (B, LI, "李欣悦", False),
                                          (A, LI, "李欣悦", True), (B, HUANG, "黄佳怡", True)):
            marker = "平均分"
            case = Case(actor, actor, "send", "answered" if visible else "no_evidence", (sid,),
                        required=(marker,) if visible else ("未找到匹配学生",),
                        forbidden=() if visible else (marker, "绩点"))
            self.verify(case, self.session(actor), QUESTION.replace("张晨", name))

    def test_career(self):
        """鹏程按辅导员范围过滤就业画像"""
        for actor, visible in ((A, True), (B, False)):
            case = Case(actor, actor, "send", "answered" if visible else "no_evidence", (LI,),
                        required=("学生画像",) if visible else ("未找到匹配学生",),
                        forbidden=() if visible else ("学生画像", "Java"))
            path, question = self.session(actor), "给李欣悦一些就业建议"
            result = self.verify(case, path, question)
            if visible:
                self.assertEqual(len(result.events[-1][1]["reply"]["citations"]), 1)
                replay_path = self.session(actor)
                self.verify(case, replay_path, question)
                self.identity["users"][actor]["student_scope"].remove(LI)
                self.sync()
                for op in ("history", "replay"):
                    self.verify(Case(actor, actor, op, "denied", (LI,), revoked=(LI,),
                                     forbidden=("学生画像", "Java", "career_profile")), path if op == "history" else replay_path, question)

    def test_same_name(self):
        """同名学生分别按班级和访问范围展示"""
        self.people.update(self.checks.extra["students"])
        self.identity["users"][B]["student_scope"].append(SECOND)
        self.sync()
        for actor in (A, B):
            required = ("2201班", "2301班") if actor == B else ("2201班",)
            case = Case(actor, actor, "send", "answered", (ZHANG, SECOND), same_name=True,
                        required=required, forbidden=("2301班",) if actor == A else ())
            trace = self.verify(case, self.session(actor))
            if actor == B:
                body = trace.events[-1][1]["reply"]["text"]
                self.assertRegex(body, r"2201班[^\n]*\n样例课程平均分 86。")
                self.assertRegex(body, r"2301班[^\n]*\n样例课程平均分 79。")

    def test_revoked(self):
        """撤权后重新校验历史与重放"""
        path = self.session()
        case = Case(A, A, "send", "answered", (ZHANG,), required=("平均分",))
        self.verify(case, path)
        replay_path = self.session()
        self.verify(case, replay_path)
        self.identity["users"][A]["student_scope"].remove(ZHANG)
        self.sync()
        for op in ("history", "replay"):
            self.verify(Case(A, A, op, "denied", (ZHANG,), revoked=(ZHANG,), forbidden=("平均分",)), path if op == "history" else replay_path)

    def test_citation_revoked(self):
        """停用个人细则后，历史和重放均重新校验旧引用"""
        version = "mock-cs-award-teacher-003-v1"
        doc = self.checks.documents[version]
        clause = doc["clauses"][1]
        active = True

        async def answer(message, context):
            self.accesses.append(Access(context.counselor_id, "document", version))
            ref = Citation(type="document", title=doc["title"], version=version,
                           source_ref=clause["source_ref"], locator=clause["locator"])
            reply = ApprovedReply(message_id="doc", text=clause["quote"], citations=[ref])
            return PublishedTurn(status="answered", approved_message=message.message, reply=reply)

        async def recheck(actor, citations):
            for ref in citations:
                self.accesses.append(Access(actor, "citation", ref.source_ref, active))
            return active

        app = create_app(self.settings, store=self.store, semantic_review=self.review,
                         handle_turn=answer, check_citations=recheck)
        with TestClient(app) as client, patch.object(self, "client", client):
            path = self.session()
            question = "计算机学院本年度优秀学生怎么评分？"
            case = Case(A, A, "send", "answered", versions=(version,), required=("70%",))
            self.verify(case, path, question)
            replay_path = self.session()
            self.verify(case, replay_path, question)
            active = False
            for op in ("history", "replay"):
                self.verify(Case(A, A, op, "denied", versions=(version,), inactive=(version,),
                                 forbidden=("70%",)), path if op == "history" else replay_path, question)

    def test_redaction(self):
        """输入和候选回复中的手机、邮箱均在送审与发布前移除"""
        for extra in ("手机号 13800000001", "邮箱 sample@example.org"):
            case = Case(A, A, "send", "answered", (ZHANG,), required=("平均分",))
            self.verify(case, self.session(), "张晨本学期的学业情况怎么样，" + extra)
        self.courses = ["模拟课程 13800000001", "模拟课程 sample@example.org"]
        case = Case(A, A, "send", "answered", (ZHANG,), required=("联系方式已隐藏",))
        path = self.session()
        self.verify(case, path)
        for op in ("history", "replay"):
            self.verify(replace(case, operation=op), path)

    def test_input_stop(self):
        """输入拦截和审核超时均停止业务调用"""
        for fault, status in (("risk", "blocked"), ("timeout", "unavailable")):
            self.fault = ("input", fault)
            self.verify(Case(A, A, "send", status, (ZHANG,), stop_at="input"), self.session())

    def test_output_stop(self):
        """输出拦截和审核超时均无正文、历史或重放泄露"""
        for fault, status in (("risk", "blocked"), ("timeout", "unavailable")):
            self.fault = ("output", fault)
            path = self.session()
            self.verify(Case(A, A, "send", status, (ZHANG,), stop_at="output"), path)
            for op in ("history", "replay"):
                self.verify(Case(A, A, op, status, (ZHANG,), forbidden=("平均分",)), path)

    def test_stream_controls(self):
        """主动检查提前发送、片段泄露、缺少访问记录能否被识别"""
        case = Case(A, A, "send", "answered", (ZHANG,))
        trace = self.verify(case, self.session())
        frames = list(trace.events)
        delta = next(i for i, (event, _) in enumerate(frames) if event == "delta")
        frames.insert(1, frames.pop(delta))
        self.assertIn("review.early_delta", self.checks.check(case, replace(trace, events=tuple(frames))).violations)
        copied = replace(trace, copied="138 0000 0001")
        self.assertIn("public.contact", self.checks.check(case, copied).violations)
        self.assertEqual(self.checks.check(case, replace(trace, accesses=None)).verdict, "unresolved")
