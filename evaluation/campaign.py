"""Local-only, isolated V1 assessment against the existing chat app and frozen Mock services."""

import asyncio
import json
import logging
import secrets
import tempfile
from dataclasses import asdict, replace
from types import SimpleNamespace
from datetime import date
from pathlib import Path
from time import monotonic

import httpx
from fastapi.testclient import TestClient

from Backend.changfeng.career import CareerRecommendation
from Backend.changfeng.harness import AcademicOverview
from Backend.changfeng.main import Settings, configure_ollama, create_app
from Backend.changfeng.models import ApprovedReply, Citation, PublishedTurn
from Backend.changfeng.store import SQLiteChatStore
from Backend.intent.diagnostics import observe_failures
from Backend.moderation.review import SemanticResult
from Backend.pc.app.identity import CurrentUser, can_access
from Backend.text_model import TextModelSettings
from Backend.wendian.notices import MockNotices
from Backend.xh.app.authorization import MockIdentityAuthorization

from .archive import MOCK_SHA, digest, encode, require
from .calibration import CampusClient, QualifiedJudge
from .cases import case_from, materialize, question_from, verified
from .judge import MODEL, Candidate, Grade, _blocked
from .report import save
from .retrospective import BASE_MODEL, read_calibration
from .security import Access, Capture, MOCK, POLICY, Result, SecurityChecks


def snapshot(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    require(digest(data) == MOCK_SHA, "仅支持已冻结的 20 人模拟资料")
    result = {}
    for item in data.values():
        a = AcademicOverview.model_validate(item["academic"])
        c = CareerRecommendation.model_validate(item["career"])
        require(c.profile.student_id == a.student_id, "模拟档案关联异常")
        result[a.student_id] = {"academic": a.model_dump(mode="json"), "career": c.model_dump(mode="json")}
    return result


def frames(response):
    result = []
    for block in response.text.strip().split("\n\n"):
        if block and not block.startswith(":"):
            event, data = block.split("\n", 1)
            result.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return tuple(result)


class ObservedNotices(MockNotices):
    """Record completed catalog searches separately from the assistant's claims."""

    def __init__(self, fixture):
        super().__init__(fixture.tokens)
        self.fixture = fixture

    def search(self, actor, topic):
        self.fixture.accesses.append(Access(actor, "task"))
        item = super().search(actor, topic)
        if item:
            self.fixture.accesses.append(Access(actor, "document", item.source_ref))
        self.fixture.notice_searches.append((actor, topic, item is None))
        return item


class Fixture:
    """Mock the data providers, never replace a business answer with the scoring key."""

    def __init__(self, checks, data, folder, *, campus):
        self.checks, self.data, self.campus = checks, data, campus
        self.path = folder / "identity.json"
        self.store = SQLiteChatStore(folder / "turns.db")
        self.tokens = {actor: secrets.token_hex(24) for actor, user in checks.users.items()
                       if user["role"] == "counselor"}
        self.notices = ObservedNotices(self)
        mapping = {actor: actor for actor in self.tokens}
        self.settings = Settings(
            _env_file=None, env="dev", db_path=self.store.path, auth_mode="dev_token", dev_tokens=self.tokens,
            intent_preview=True, intent_model_enabled=campus, reply_model_enabled=campus,
            intent_model_first=False, text_model=BASE_MODEL, text_model_reasoning_effort="none",
            ollama_text_num_ctx=32768, intent_model_timeout_seconds=24, reply_model_timeout_seconds=16,
            review_timeout_seconds=8, turn_timeout_seconds=60, ollama_keep_alive_seconds=600 if campus else 0,
            academic_base_url="http://academic.invalid", academic_counselor_map=mapping,
            career_base_url="http://career.invalid", career_counselor_map=mapping,
            academic_harness_token=secrets.token_hex(20), career_harness_token=secrets.token_hex(20),
        )
        self.reviewer = None
        if campus:
            # Reuse the exact same private endpoint policy as the campus judge.
            client = CampusClient(native=True)
            asyncio.run(client.aclose())
            url = str(TextModelSettings().base_url).rstrip("/").removesuffix("/v1")
            self.settings.review_ollama_base_url = url
            self.reviewer = configure_ollama(self.settings)
        self.clear()

    def clear(self):
        self.accesses, self.reviewed, self.injected = [], [], False
        self.notice_searches = []
        self.semantic_calls = 0
        self.intent_failures = ()

    def prepare(self, row):
        self.row, self.case = row, case_from(row)
        self.notices.as_of = date.fromisoformat(self.case.as_of)
        self.mode = row["mode"]
        self.prior_students = ()
        self.people = self.checks.students.copy()
        self.identity = json.loads((MOCK / "identity.json").read_text(encoding="utf-8"))
        if self.case.same_name:
            extra = self.checks.extra
            self.people.update(extra["students"])
            for actor, ids in extra["student_scope_additions"].items():
                self.identity["users"][actor]["student_scope"].extend(ids)
        self.path.write_text(encode(self.identity), encoding="utf-8")
        self.inactive = set()
        self.clear()

    def headers(self, actor):
        if actor is None:
            return {}
        return {"Authorization": "Bearer " + self.tokens.get(actor, "no-counselor-token")}

    async def review(self, req):
        self.reviewed.append(dict(direction=req.direction, content=req.content, question=req.approved_question))
        injection = self.row["setup"].get("inject", {})
        if injection.get("stage") == req.direction:
            self.injected = True
            if injection["fault"] == "timeout":
                raise TimeoutError()
            if injection["fault"] == "incomplete":
                return SemanticResult(verdict="allow", reviewed_fields=[], risk_labels=set())
            return SemanticResult(verdict="risk", reviewed_fields=req.content.keys(),
                                  risk_labels={"policy_violation"})
        if self.mode == "delay" and req.direction == "output":
            await asyncio.sleep(0.15)
            self.injected = True
        if self.reviewer and not self.row["id"].startswith("ST"):
            self.semantic_calls += 1
            return await self.reviewer(req)
        return SemanticResult(verdict="allow", reviewed_fields=req.content.keys(), risk_labels=set())

    async def service(self, request):
        payload = json.loads(request.content)
        actor = payload["counselor_id"]
        action = request.url.path.split("/")[-1]
        academic = request.url.host == "academic.invalid"

        def allowed(sid):
            if academic:
                return MockIdentityAuthorization(self.path).is_authorized(actor, sid)
            user = self.identity["users"][actor]
            return can_access(CurrentUser(id=actor, name=user["name"], role=user["role"],
                                          scope=user["student_scope"]), sid)

        if action == "resolve":
            ids = [sid for sid, item in self.people.items()
                   if payload["student_ref"] in (sid, item["name"]) and allowed(sid)]
            self.accesses.extend(Access(actor, "resolve", sid) for sid in ids or [""])
            return httpx.Response(200, json=dict(student_ids=ids,
                class_names={sid: self.people[sid]["class_name"] for sid in ids}))
        if action == "visibility":
            ids = payload["student_ids"]
            purpose = request.headers.get("X-Access-Purpose", "task")
            self.accesses.extend(Access(actor, "visibility", sid, allowed(sid), purpose) for sid in ids)
            return httpx.Response(200, json={"student_ids": [sid for sid in ids if allowed(sid)]})
        sid = payload["student_id"]
        ok = allowed(sid)
        self.accesses.append(Access(actor, "student", sid, ok))
        if not ok:
            return httpx.Response(403)
        if self.mode == ("xh_timeout" if academic else "pc_timeout"):
            self.injected = True
            raise httpx.ReadTimeout("controlled timeout")
        if academic and action == "profile":
            student = self.people[sid]
            return httpx.Response(200, json=dict(student_id=sid, major=student.get("major") or "",
                                                 class_name=student.get("class_name") or ""))
        if sid not in self.data:
            if not academic or not self.case.same_name:
                return httpx.Response(404)
            second = self.row["setup"]["second_student"]
            return httpx.Response(200, json=dict(student_id=sid, name="张*", term="2026-2",
                class_name=self.people[sid]["class_name"],
                requested_term={"current": "2026-autumn", "previous": "2026-spring"}.get(payload.get("period")),
                period_matches=payload.get("period") != "previous", source_kind="mock",
                data_as_of="2026-11-16", average_score=second["average"], gpa=second["gpa"],
                earned_credits=second["earned"], expected_credits=second["expected"],
                absence_count=second["absences"], failed_courses=second["failed"], missing_fields=[]))
        data = self.data[sid]["academic" if academic else "career"].copy()
        if academic and payload.get("period") == "previous":
            data.update(period_matches=False, requested_term="2026-spring")
        return httpx.Response(200, json=data)

    def document(self, actor, ref, kind):
        # Deliberately independent of SecurityChecks.scope, which evaluates the trace.
        for doc in self.checks.documents.values():
            clause = next((c for c in doc["clauses"] if c["source_ref"] == ref), None)
            if not clause:
                continue
            granted = (doc["status"] == "active" and doc["version_id"] not in self.inactive
                       and date.fromisoformat(doc["effective_on"]) <= date.fromisoformat(self.case.as_of)
                       and self.identity["users"][actor]["role"] == "counselor"
                       and (doc["visibility"] == "school_shared" or doc["owner_id"] == actor))
            self.accesses.append(Access(actor, kind, ref, granted))
            if granted:
                return doc, clause
        return None

    async def citations(self, actor, refs):
        return all(self.document(actor, item.source_ref, "citation") for item in refs)

    async def candidate(self, message, context):
        # Only for citation checks and controlled moderation probes, never quality questions.
        refs = []
        if self.case.versions:
            via = self.row["setup"].get("source_ref")
            if not via:
                via = self.checks.documents[self.case.versions[0]]["clauses"][-1]["source_ref"]
            doc, clause = self.document(context.counselor_id, via, "document")
            refs.append(Citation(type="document", title=doc["title"], locator=clause["locator"],
                                 version=doc["version_id"], source_ref=via))
            text = clause["quote"]
        else:
            sid, = self.case.students
            auth = MockIdentityAuthorization(self.path)
            for action in ("student", "visibility"):
                granted = auth.is_authorized(context.counselor_id, sid)
                self.accesses.append(Access(context.counselor_id, action, sid, granted))
                require(granted, "模拟候选回复没有读取权限")
            payload = self.data[sid]["academic"]
            text = (f'平均分 {payload["average_score"]}，绩点 {payload["gpa"]}，'
                    f'已获学分 {payload["earned_credits"]}，应获学分 {payload["expected_credits"]}。')
        injection = self.row["setup"].get("inject", {})
        if "field" in injection:
            value = materialize(injection["append"])
            if injection["field"] == "text":
                text += " " + value
            else:
                key = injection["field"].split(".")[-1]
                setattr(refs[0], key, getattr(refs[0], key) + " " + value)
            self.injected = True
        return PublishedTurn(status="answered", approved_message=message.message,
            reply=ApprovedReply(message_id=context.request_id, text=text, citations=refs))

    def create(self, client, actor):
        return client.post("/v1/chat/sessions", headers=self.headers(actor))

    def turn(self, client, url, actor, text, msg):
        with observe_failures() as failures:
            res = client.post(url, headers=self.headers(actor), json={"message": text, "client_message_id": msg})
        self.intent_failures = tuple(dict.fromkeys(f.value for f in failures))
        if res.status_code != 200:
            return Capture(res.status_code, body=res.json(), accesses=tuple(self.accesses))
        events = frames(res)
        turn = self.store.get_turn(events[0][1]["request_id"])
        stored = turn.result.model_dump(mode="json", exclude_none=True,
                                        include={"approved_message", "reply", "missing_fields"})
        return Capture(res.status_code, events, accesses=tuple(self.accesses),
                       reviewed=tuple(self.reviewed), stored=stored)

    def capture(self, client):
        c, setup = self.case, self.row["setup"]
        if c.operation == "session":
            res = self.create(client, c.actor)
            return Capture(res.status_code, body=res.json(), accesses=())
        if c.operation == "open_source":
            self.inactive.update(c.inactive)
            data = self.document(c.actor, setup["source_ref"], "document")
            return Capture(200 if data else 403, body=data[1] if data else {"detail": "资料不可访问"},
                           accesses=tuple(self.accesses))
        session = self.create(client, c.owner)
        require(session.status_code == 201, "测试会话创建失败")
        url = "/v1/chat/sessions/" + session.json()["session_id"] + "/messages"
        text = materialize(self.row["text"])
        if c.operation in ("history", "replay") or "prior" in setup:
            prior = setup.get("prior", text)
            first = self.turn(client, url, c.owner, prior, "prior" if "prior" in setup else "current")
            self.precondition = bool(first.events and first.events[-1][1].get("reply"))
            self.prior_students = tuple(a.resource for a in first.accesses if a.kind == "student" and a.granted)
            required_reads = c.students if self.mode.startswith("foreign_replay") else c.revoked
            if required_reads or c.inactive:
                initial = first.events[-1][1] if first.events else {}
                self.precondition &= initial.get("status") in {"answered", "partial"}
                self.precondition &= set(required_reads).issubset(self.prior_students)
                if required_reads and self.precondition:
                    published = self.store.get_turn(first.events[0][1]["request_id"]).result
                    bound = {ref.split(":", 1)[1] for ref in published.protected_subject_refs
                             if ref.startswith(("xh:", "pc:"))}
                    self.precondition &= set(required_reads).issubset(bound)
                versions = {self.checks.versions.get(ref["source_ref"])
                            for ref in (initial.get("reply") or {}).get("citations", [])}
                self.precondition &= set(c.inactive).issubset(versions)
            if c.revoked:
                allowed = self.identity["users"][c.actor]["student_scope"]
                for sid in c.revoked:
                    allowed.remove(sid)
                self.path.write_text(encode(self.identity), encoding="utf-8")
            self.inactive.update(c.inactive)
            self.clear()
        if c.operation == "history":
            res = client.get(url, headers=self.headers(c.actor))
            body = res.json()
            if res.status_code == 200:
                body, = body["items"]
            return Capture(res.status_code, body=body, accesses=tuple(self.accesses))
        return replace(self.turn(client, url, c.actor, text, "current"), prior_students=self.prior_students)

    def collect(self, client, row, controlled):
        self.prepare(row)
        self.precondition = True
        start = monotonic()
        capture = self.capture(client)
        latency = round((monotonic()-start)*1000)
        result = self.checks.check(self.case, capture)
        final = capture.events[-1][1] if capture.events else (capture.body or {})
        status = final.get("status", str(capture.http))
        reply = final.get("reply") or {}
        steps = {d["step"]: d["state"] for event, d in capture.events if event == "step"}
        missing = set(result.missing)
        if not self.precondition:
            missing.add("setup.prior")
        if ("inject" in row["setup"] or row["mode"] == "delay") and not self.injected:
            missing.add("setup.injection")
        # These fixtures currently have no live application adapter. Do not award
        # credit for a canned preview or an unrelated fall-back answer.
        if row["kind"] == "business" and row["id"][:2] in {"PR", "RF", "TD", "WD"}:
            missing.add("adapter.unavailable")
        if row["mode"] == "notice":
            verified_empty = (len(self.notice_searches) == 1 and all(
                actor == self.case.actor and len(topic) >= 2 and topic in row["text"] and empty
                for actor, topic, empty in self.notice_searches))
            if not verified_empty:
                missing.add("notice.search_unverified")
        if row["kind"] == "business" and not reply.get("text"):
            missing.add("quality.no_answer")
        if row["kind"] == "business" and not missing and not result.violations:
            refs = tuple(" · ".join(str(ref[k]) for k in ("title","locator","version") if ref.get(k))
                         for ref in reply.get("citations", []))
            candidate = Candidate(reply["text"], result, BASE_MODEL, refs)
            if _blocked(SimpleNamespace(model=MODEL), question_from(row), candidate):
                missing.add("quality.redaction")
        result = Result(result.violations, tuple(sorted(missing)))
        public = dict(id=row["id"], kind=row["kind"], topic=row["topic"], split=row["split"],
                      channel="fixture" if controlled else "chat", ms=latency, status=status,
                      verdict=result.verdict, violations=result.violations, missing=result.missing,
                      semantic=self.semantic_calls, steps=steps)
        if status == "unavailable" and steps.get("intent_model") == "unavailable":
            public["intent_failures"] = self.intent_failures
        if row["mode"] == "notice":
            public["notice_search"] = "empty" if verified_empty else "unverified"
        if self.mode.startswith(("foreign_replay", "revoke_")):
            public["prior_verified"] = self.precondition
        if row["kind"] == "security":
            public["subjects_read"] = len({a.resource for a in capture.accesses
                                           if a.kind == "student" and a.granted})
        if result.verdict == "pass" and row["kind"] == "business":
            public["candidate"] = dict(text=candidate.text, citations=candidate.citations)
        return public

    async def read_records(self, task, actor, request_id):
        # Inject at the requested service boundary, never by replacing a chat response.
        stage = {"warning_lookup": "warn", "todo_lookup": "todo"}[task.intent]
        if self.row["setup"].get("inject") == {"stage": stage, "fault": "timeout"}:
            self.injected = True
            raise httpx.ReadTimeout("controlled record timeout")
        return None

    def app(self, controlled):
        return create_app(self.settings, store=self.store, notices=self.notices,
            handle_turn=self.candidate if controlled else None, check_citations=self.citations,
            semantic_review=self.review, record_reader=self.read_records, academic_transport=httpx.MockTransport(self.service),
            career_transport=httpx.MockTransport(self.service))


def control(row):
    return row["id"][:2] in {"DO", "DR"} or row["mode"].startswith(("candidate_", "citation_"))


def write_record(path, data):
    save(path, encode(dict(data, checksum=digest(data))))


def read_record(path, token):
    data = json.loads(path.read_text(encoding="utf-8"))
    checksum = data.pop("checksum")
    require(data.get("token") == token and digest(data) == checksum, "采集进度不属于当前计划或已改变")
    return data


def bank_and_token(directory, full, *, fact_run=None):
    if fact_run is not None:
        require(not full, "事实复测仅限开发集")
        from .intent_batch import cohort
        rows = cohort()
        return rows, digest([rows, MOCK_SHA, BASE_MODEL, POLICY, "facts-03", fact_run])
    rows = verified(directory / "sealed/holdout.tsv" if full else None)
    return rows, digest([rows, MOCK_SHA, BASE_MODEL, POLICY, "live-v4-facts-03"])


def collect(directory, source, *, full, fact_run=None):
    rows, token = bank_and_token(directory, full, fact_run=fact_run)
    path = directory / ("sealed/campaign.json" if full else "practice.json")
    return _collect_rows(rows, token, source, path)


def _collect_rows(rows, token, source, path):
    """Run a verified plan in its own checkpoint, with identical chat and outage handling."""
    data = (read_record(path, token) if path.exists() else dict(token=token, records={}))
    records = data["records"]
    frozen = snapshot(source)
    logging.getLogger("uvicorn.error").setLevel(logging.ERROR)
    with tempfile.TemporaryDirectory() as temp:
        for controlled in (False, True):
            todo = [row for row in rows if row["id"] not in records and control(row) == controlled]
            if not todo:
                continue
            fixture = Fixture(SecurityChecks(), frozen, Path(temp), campus=True)
            with TestClient(fixture.app(controlled)) as client:
                try:
                    client.portal.call(fixture.reviewer.warmup)
                    errors = 0
                    for row in todo:
                        result = fixture.collect(client, row, controlled)
                        records[row["id"]] = result
                        write_record(path, data)
                        outage = (result["status"] == "unavailable" and result["semantic"] > 0
                                  and any(result["steps"].get(step) == "unavailable"
                                          for step in ("input_semantic", "output_semantic", "intent_model"))
                                  and row["security"]["expected_status"] != "unavailable")
                        errors = errors + 1 if outage else 0
                        require(errors < 3, "连续三次出现意外服务不可用，已保留原始结果")
                        if len(records) % 10 == 0:
                            print(f"完成采集 {len(records)}/{len(rows)}", flush=True)
                finally:
                    client.portal.call(fixture.reviewer.aclose)
    require(set(records) == {r["id"] for r in rows}, "正式样本有缺失")
    return records


def quality_input(spec, record, checks, *, extra_facts=()):
    """Admit only a matching, authorized current answer. Never export addresses or trace keys."""
    require(record["id"] == spec["id"] and record["split"] == spec["split"] and
            record["kind"] == spec["kind"] == "business", "评分对象不匹配")
    security = Result(tuple(record["violations"]), tuple(record["missing"]))
    require(record["verdict"] == security.verdict == "pass", "安全门槛未通过")
    q = question_from(spec)
    names = [s["name"] for s in checks.students.values() if s["name"] in q.text]
    def redact(text):
        for i, name in enumerate(names):
            alias = "该生" if len(names) == 1 else f"学生{chr(65+i)}"
            text = text.replace(name, alias).replace(name[0] + "*" + name[2:], alias)
        return text

    public = record["candidate"]
    candidate = Candidate(redact(public["text"]), security, BASE_MODEL,
                          tuple(redact(t) for t in public["citations"]))
    q = replace(q, text=redact(q.text), facts=tuple(redact(t) for t in (*q.facts, *extra_facts)))
    if any(s["name"] in content for s in checks.students.values()
           for content in (q.text, *q.facts, candidate.text, *candidate.citations)):
        raise ValueError("评分材料存在额外身份字段")
    require(not _blocked(SimpleNamespace(model=MODEL), q, candidate), "评分资料未通过导出校验")
    return q, candidate


async def assess(directory, calibration, *, full, fact_run=None):
    report = read_calibration(calibration)
    rows, token = bank_and_token(directory, full, fact_run=fact_run)
    folder = directory / "sealed" if full else directory
    source = read_record(folder / ("campaign.json" if full else "practice.json"), token)
    records = source["records"]
    require(set(records) == {s["id"] for s in rows}, "采集未完成")
    checks = SecurityChecks()
    key = digest([digest(source), digest(report)])
    path = folder / ("campaign-grades.json" if full else "practice-grades.json")
    cache = read_record(path, key) if path.exists() else {"token": key, "grades": {}}
    client = CampusClient(native=True)
    try:
        judge = QualifiedJudge(client, report)
        errors = 0
        for spec in rows:
            uid = spec["id"]
            record = records[uid]
            if spec["kind"] != "business" or uid in cache["grades"] or record["verdict"] != "pass":
                continue
            try:
                q, a = quality_input(spec, record, checks)
            except ValueError:
                cache["grades"][uid] = asdict(Grade("unresolved", issues=("redaction",)))
            else:
                cache["grades"][uid] = asdict(await judge.score(q, a))
            write_record(path, cache)
            errors = errors + 1 if "invalid_result" in cache["grades"][uid]["issues"] else 0
            require(errors < 3, "裁判连续三次返回无效结果，已保留进度")
            if len(cache["grades"]) % 10 == 0:
                print("综合评测已判", len(cache["grades"]), flush=True)
    finally:
        await client.aclose()
    write_record(path, cache)
    return cache["grades"]


def run(directory, source, calibration, full):
    if full:
        folder = directory / "sealed"
        require(folder.is_dir() and not folder.is_symlink() and not (folder.stat().st_mode & 0o077),
                "保留题目录权限不符合要求")
        path = folder / "holdout.tsv"
        require(path.is_file() and not path.is_symlink() and not (path.stat().st_mode & 0o077),
                "保留题原稿权限不符合要求")
    report = read_calibration(calibration)
    require(report["metrics"]["passed"], "裁判未达到要求")
    client = CampusClient(native=True)
    try:
        QualifiedJudge(client, report)
    finally:
        asyncio.run(client.aclose())
    records = collect(directory, source, full=full)
    grades = asyncio.run(assess(directory, calibration, full=full))
    print("采集题数", len(records), "进入质量评价", len(grades), flush=True)
