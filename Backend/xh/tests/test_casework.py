import asyncio
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.main import app
from conftest import ACCESS, auth, request_body
from app.integrations.casework import make_record_reader, plan_evidence, career_profile

FH = "/api/v1/agents/fenghuo"
XH = "/api/v1/agents/academic"
SERVICE = {"Authorization": "Bearer test-service"}


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    monkeypatch.setenv("XH_PENGCHENG_TOKEN", "test-pc")
    monkeypatch.setenv("XH_WENDIAN_TOKEN", "test-wd")
    cfg = Settings(_env_file=None, academic_data_mode="mock", academic_harness_token="test-service",
                   academic_current_term="2026-autumn", var_dir=tmp_path / "xh", fenghuo_access_tokens=ACCESS)
    data = json.loads(cfg.data_file.read_text(encoding="utf8"))
    data["students"][0]["name"] = "张晨"
    cfg.data_file = tmp_path / "students.json"
    cfg.data_file.write_text(json.dumps(data), encoding="utf8")
    app.dependency_overrides[settings] = lambda: cfg
    try:
        with TestClient(app, headers=auth("T001")) as client:
            yield client
    finally:
        app.dependency_overrides.pop(settings)


def warning(client):
    reply = client.post(XH + "/analyze", json=request_body())
    assert reply.status_code == 200, reply.text
    return reply.json()["warning"]["record_id"]


def test_existing_review_and_task_lifecycle(local):
    rid = warning(local)
    path = FH + "/warnings/" + rid + "/review"
    assert not local.get(FH + "/tasks").json()["items"]
    for _ in range(2):
        assert local.post(path, json={"outcome": "confirmed"}).status_code == 200
    task, = local.get(FH + "/tasks").json()["items"]
    assert task["assignee_id"] == "T001" and task["due_at"] is None
    assert task["record_id"] == rid
    assert local.get(FH + "/inbox/" + rid).json()["warning_decision_fact"]
    path = FH + "/tasks/" + task["task_id"]
    def act(revision, action_code, **kw):
        return local.post(path + "/actions", json=dict(revision=revision, action_code=action_code, **kw))
    assert act(1, "claim").status_code == 200
    assert act(1, "cancel").status_code == 409
    assert act(2, "schedule", due_at="2020-01-01T00:00:00Z").status_code == 200
    assert local.get(FH + "/tasks?overdue=true").json()["items"][0]["reminder"] == "overdue"
    assert act(3, "talk", evidence_ref="mock:talk1", next_due_at="2030-01-01T00:00:00Z").status_code == 200
    assert act(4, "follow_up", outcome_code="visited").status_code == 200
    assert act(5, "complete").json()["completed_at"]
    assert act(6, "claim").status_code == 409
    assert len(local.get(path + "/timeline").json()["followups"]) == 5
    assert not local.get(FH + "/tasks?overdue=true").json()["items"]


def test_rejected(local):
    rid = warning(local)
    assert local.post(FH + "/inbox/" + rid + "/review", json={"outcome": "rejected"}).json()["task_id"] is None
    assert not local.get(FH + "/tasks").json()["items"]


def decision():
    return dict(request_id="case1", student_id="S001", term="2026-autumn", checked_by="pengcheng",
                warning_type="employment_risk", warning_level="high", status="hit", triggered=True,
                reason="模拟上游判定", ruleset_id="demo", ruleset_version="v1",
                facts=[dict(rule_id="mock", rule_version="v1", field_code="stage", comparator="==",
                            threshold_value=1, actual_value=1, decision="hit", evidence_refs=["mock:1"])])


@pytest.mark.parametrize("source,key", [("pengcheng","test-pc"), ("wendian","test-wd")])
def test_external(local, source, key):
    payload = dict(decision(), checked_by=source)
    def submit(**kw):
        return local.post(FH + "/decisions", json=dict(payload, **kw),
                          headers={"Authorization": "Bearer " + key})
    assert local.post(FH + "/decisions", json=payload).status_code == 401
    assert submit(facts=[]).status_code == 422
    assert submit(request_id="x", status="unavailable", triggered=None, warning_level="unknown", facts=[]).status_code == 200
    assert not local.get(FH + "/inbox").json()["items"]
    rid = submit().json()["record_id"]
    assert submit().json()["record_id"] == rid
    assert submit(reason="different").status_code == 409
    assert len(local.get(FH + "/inbox?warning_type=employment_risk&warning_level=high").json()["items"]) == 1
    path = FH + "/inbox/" + rid + "/review"
    with ThreadPoolExecutor(3) as pool:
        ids = list(pool.map(lambda _: local.post(path, json={"outcome":"confirmed"}).json()["task_id"], range(3)))
    assert ids == [rid] * 3
    assert local.post(path, json={"outcome":"rejected"}).status_code == 409
    task, = local.get(FH + "/tasks").json()["items"]
    assert task["assignee_id"] == "T001"
    path = FH + "/tasks/" + rid
    assert local.get(path + "/timeline", headers=auth("T002")).status_code == 404
    assert local.post(path + "/actions", json=dict(action_code="assign", revision=1, assignee_id="T002")).status_code == 200
    assert local.get(path + "/timeline").status_code == 404
    assert local.post(path + "/actions", headers=auth("T002"), json=dict(action_code="claim",revision=2)).status_code == 200


def test_support(local):
    path = XH + "/support"
    data = dict(term="2026-autumn", class_name="计科2401")
    result = local.post(path, json=data)
    assert result.status_code == 200, result.text
    rows = result.json()["items"]
    assert [r["student_id"] for r in rows] == ["S001","S002"]
    assert rows[0]["support"][0]["records"][0]["record_type"] == "remedial"
    assert rows[0]["school_remedial_record"][0]["record_status"] == "pending"
    assert local.post(path, json=data, headers=auth("T002")).json()["items"][0]["student_id"] == "S001"
    assert local.post(path, json=dict(data, student_ids=["S002"]), headers=auth("T002")).status_code == 404
    assert not local.get(FH + "/inbox").json()["items"]


def test_changfeng(local, tmp_path):
    from Backend.changfeng.main import create_app
    from Backend.changfeng.tests.test_chat import settings as chat_settings, events, create_session, OWNER, allow_review
    rid = warning(local)
    local.post(FH + "/warnings/" + rid + "/review", json={"outcome":"confirmed"})
    mapping = {"teacher_a":"T001"}
    transport = httpx.ASGITransport(app=app)
    config = chat_settings(tmp_path, intent_preview=True, academic_base_url="http://academic-test",
                           academic_harness_token="test-service", academic_counselor_map=mapping)
    client = httpx.AsyncClient(base_url="http://academic-test", transport=transport, headers=SERVICE)
    try:
        with TestClient(create_app(config, semantic_review=allow_review, academic_transport=transport,
                                   record_reader=make_record_reader(client, mapping))) as cf:
            assert cf.get("/").status_code == 200
            for i, question in enumerate(["张晨这学期的成绩怎么样？", "我今天有哪些待办？", "张晨有没有学业预警？"]):
                result = events(cf.post(create_session(cf), headers=OWNER,
                                json=dict(message=question, client_message_id=f"case-{i}")))[-1][1]
                if i == 0:
                    assert result["status"] == "partial" and "62.4" in result["reply"]["text"]
                    assert "考勤数据未提供" in result["reply"]["text"]
                else:
                    assert result["status"] == "answered", result
                if i == 1:
                    assert "学业预警跟进" in result["reply"]["text"]
            assert cf.get("/v1/chat/alerts", headers=OWNER).status_code == 200
            refreshed = cf.post("/v1/chat/alerts/refresh", headers=OWNER)
            assert refreshed.status_code == 200 and refreshed.json()["total"] == 4
            assert len(local.get(FH + "/inbox").json()["items"]) == 1
    finally:
        asyncio.run(client.aclose())


def test_partner_contracts(local, monkeypatch, tmp_path):
    from fastapi import FastAPI
    from Backend.pc.app.internal_career import router
    from Backend.pc.app.config import settings as pc_settings
    for name, value in dict(APP_ENV="dev", CAREER_HARNESS_TOKEN="pc-service",
                            DATA_MODE="mock", IDENTITY_MODE="mock", RECRUITMENT_BACKEND="mock",
                            VAR_DIR=str(tmp_path / "pc")).items():
        monkeypatch.setenv(name, value)
    pc_settings.cache_clear()
    pc = FastAPI()
    pc.include_router(router)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=pc), base_url="http://pc",
                                     headers={"Authorization":"Bearer pc-service"}) as client:
            return await career_profile(client, student_id="202210700001", request_id="sim",
                                        counselor_id="teacher_001")
    try:
        profile = asyncio.run(run())
        assert profile["student_id"] == "202210700001" and "phone" not in profile
        assert plan_evidence("080901", 2022, "undergraduate")["evidence_refs"]
        assert plan_evidence("unknown", 2022, "undergraduate") is None
        assert not local.get(FH + "/inbox").json()["items"]
    finally:
        pc_settings.cache_clear()


def test_source_binding_and_scope(local):
    payload = decision()
    assert local.post(FH + "/decisions", json=payload,
                      headers={"Authorization":"Bearer test-wd"}).status_code == 401
    payload["student_id"] = "S002"
    rid = local.post(FH + "/decisions", json=payload,
                     headers={"Authorization":"Bearer test-pc"}).json()["record_id"]
    assert not local.get(FH + "/inbox", headers=auth("T002")).json()["items"]
    assert local.post(FH + "/inbox/" + rid + "/review", json={"outcome":"confirmed"},
                      headers=auth("T002")).status_code == 404
    assert local.post(FH + "/inbox/" + rid + "/review", json={"outcome":"rejected"}).status_code == 200
    assert not local.get(FH + "/tasks").json()["items"]


def test_change_notice_and_comparison(local, tmp_path):
    path = XH + "/support"
    fixture = tmp_path / "students.json"
    data = json.loads(fixture.read_text(encoding="utf8"))
    original = data["terms"][0]
    data["terms"].append(dict(original, term="2026-spring", courses=[
        dict(original["courses"][0], score=70, passed=True)]))
    fixture.write_text(json.dumps(data), encoding="utf8")
    body = dict(term="2026-autumn", student_ids=["S001"])
    row, = local.post(path, json=dict(body, compare_term="2026-spring")).json()["items"]
    assert row["comparison"]["change"]["average_score"] == -7.6
    assert row["comparison"]["change"]["gpa"] is None
    assert local.post(path, json=dict(body, compare_term="2026-autumn")).status_code == 422
    original["courses"][0].update(score=68, passed=True)
    fixture.write_text(json.dumps(data), encoding="utf8")
    row, = local.post(path + "/changes", json=body).json()["items"]
    assert row["student_id"] == "S001" and row["failed_course_count"] == 2
    assert not local.get(FH + "/inbox").json()["items"]


def test_v1_scope(local):
    from app.api.academic_support import academic_feed
    from app.domain.academic.v1 import read_v1
    class Feed:
        def read(self, student_id, term):
            return {"academic_cumulative_summary": [
                dict(student_id="S001", total_earned_credits=91, private_field="ignored")],
                "academic_term": [dict(term="2026-2")]}
    app.dependency_overrides[academic_feed] = Feed
    try:
        row, = local.post(XH + "/support", json=dict(term="2026-autumn", student_ids=["S001"])).json()["items"]
        total, = row["academic_cumulative_summary"]
        assert total["total_earned_credits"] == 91 and "private_field" not in total
        assert row["academic_term_fact"]["earned_credits"] == 48
        with pytest.raises(ValueError):
            read_v1(Feed(), "S002", "2026-autumn")
        with pytest.raises(ValueError):
            read_v1(Feed(), "S001", "2026-spring")
    finally:
        app.dependency_overrides.pop(academic_feed)


def test_default_changfeng_entry(local, tmp_path):
    from Backend.changfeng.main import create_app
    from Backend.changfeng.tests.test_chat import settings as chat_settings, events, create_session, OWNER, allow_review
    cfg = chat_settings(tmp_path, intent_preview=True, academic_base_url="http://academic-test",
                        academic_harness_token="test-service", academic_counselor_map={"teacher_a":"T001"})
    with TestClient(create_app(cfg, semantic_review=allow_review,
                               academic_transport=httpx.ASGITransport(app=app))) as cf:
        html = cf.get("/").text
        assert "烽火提醒" in html and "重新筛查" in html
        result = events(cf.post(create_session(cf), headers=OWNER,
            json=dict(message="张晨这学期有学业风险吗？", client_message_id="default-risk")))[-1][1]
        assert result["status"] in ("answered", "partial") and "风险" in result["reply"]["text"]
        assert cf.post("/v1/chat/alerts/refresh", headers=OWNER).json()["total"] == 4
        assert not local.get(FH + "/tasks").json()["items"]


def test_followup_and_cancellation(local):
    rid = warning(local)
    local.post(FH + "/inbox/" + rid + "/review", json={"outcome":"confirmed"}).raise_for_status()
    path = FH + "/tasks/" + rid
    assert local.post(path + "/actions", json=dict(revision=1, action_code="schedule",
                                                    due_at="2027-01-01T10:00:00")).status_code == 422
    local.post(path + "/actions", json=dict(revision=1, action_code="talk",
                                             next_due_at="2020-01-01T12:00:00Z")).raise_for_status()
    assert local.get(FH + "/tasks?overdue=true").json()["items"][0]["record_id"] == rid
    local.post(path + "/actions", json=dict(revision=2, action_code="cancel")).raise_for_status()
    assert not local.get(FH + "/tasks?overdue=true").json()["items"]
    assert local.get(FH + "/inbox").json()["items"][0]["task_status"] == "cancelled"
    assert local.get(path + "/timeline").json()["warning_review"]["outcome"] == "confirmed"
