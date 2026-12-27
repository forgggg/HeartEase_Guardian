"""Synthetic regressions for the academic and embedded warning paths."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from app.domain.casework import cases
from conftest import auth, request_body
from test_casework import FH, XH, SERVICE, local, warning, decision


def records(client, intent, **fields):
    r = client.post("/internal/v1/academic/work-records", headers=SERVICE,
                    json=dict(request_id="turn1", counselor_id="T001", intent=intent, **fields))
    r.raise_for_status()
    return r.json()["text"]


def change(tmp_path, fn):
    path = tmp_path / "students.json"
    state = json.loads(path.read_text(encoding="utf8"))
    fn(state["terms"][0])
    path.write_text(json.dumps(state), encoding="utf8")


def confirm(client, rid):
    return client.post(f"{FH}/inbox/{rid}/review", json={"outcome": "confirmed"})


def action(client, rid, rev, code, **kw):
    return client.post(f"{FH}/tasks/{rid}/actions", json=dict(revision=rev, action_code=code, **kw))


def test_alias_replay_reasons_and_advice(local):
    body = request_body()
    first = local.post(XH + "/analyze", json=dict(body, term="2026-2"))
    assert first.status_code == 200
    assert first.json() == local.post(XH + "/analyze", json=body).json()
    assert "高等数学" in str(first.json()["recommendations"])
    second = local.post(XH + "/analyze", json=dict(body, request_id="retry"))
    assert second.json()["warning"]["record_id"] == first.json()["warning"]["record_id"]
    assert len(local.get(FH + "/inbox").json()["items"]) == 1
    text = records(local, "warning_lookup", student_ref="S001")
    assert "缺勤次数8" in text and ">= 5" in text and "FH_DEMO_002" in text and "待复核" in text
    assert local.post(XH + "/support", json={"term":"2026-3"}).status_code == 422


@pytest.mark.parametrize("issue", ["score","credit","duplicate","negative","term"])
def test_invalid_facts_block_decision(local, tmp_path, issue):
    def mutate(row):
        if issue == "score":
            row["courses"][0]["score"] = 104
        elif issue == "credit":
            row["credits"]["earned_credits"] = -1
        elif issue == "duplicate":
            row["courses"].append(row["courses"][0])
        elif issue == "negative":
            row["attendance"][0]["absence_count"] = -2
        else:
            row["term"] = "2023-spring"
    change(tmp_path, mutate)
    res = local.post(XH + "/analyze", json=request_body())
    assert res.status_code in (422, 503)
    rows = local.post(XH + "/support", json={"term":"2026-2","student_ids":["S001","S002"]}).json()["items"]
    assert {r["student_id"]:r["status"] for r in rows} == {"S001":"insufficient_data","S002":"miss"}
    assert not local.get(FH + "/inbox").json()["items"]


def test_cache_and_ranking(local, tmp_path):
    def run():
        return local.post(XH + "/support/changes", json={"term":"2026-2","student_ids":["S004","S001","S001"]}).json()
    first = run()
    assert [r["student_id"] for r in first["items"]] == ["S001","S004"]
    assert first["items"][0]["explanation"]["credit_gap"] == 12
    assert len(first["items"][0]["suggestions"]) >= 2
    assert run()["reused"] == 2
    change(tmp_path, lambda row: row["courses"][0].update(score=61, passed=True))
    after = run()
    assert after["recomputed"] == after["reused"] == 1
    assert after["items"][0]["failed_course_count"] == 2
    rid = local.post(XH+"/analyze", json=request_body("S004","rank")).json()["warning"]["record_id"]
    confirm(local,rid).raise_for_status()
    action(local,rid,1,"schedule",due_at="2027-05-03T00:00:00Z").raise_for_status()
    assert run()["items"][0]["student_id"] == "S004"


def test_repair_and_racing_claims(local, tmp_path, monkeypatch):
    rid = warning(local)
    port = cases(tmp_path/"xh")
    with monkeypatch.context() as m:
        def fail(*args):
            raise RuntimeError("temporary")
        m.setattr(port, "resolve", fail)
        assert confirm(local,rid).json()["code"] == "TASK_SYNC_PENDING"
        assert local.get(FH+"/tasks").status_code == 503
    assert len(local.get(FH+"/tasks").json()["items"]) == 1
    confirm(local,rid).raise_for_status()
    with ThreadPoolExecutor(4) as pool:
        codes = list(pool.map(lambda _: action(local,rid,1,"claim").status_code, range(4)))
    assert sorted(codes) == [200,409,409,409]
    assert len(port.history(rid)) == 1


def test_due_date_transfer_and_history(local):
    rid = warning(local)
    confirm(local,rid).raise_for_status()
    stamp = datetime.now(timezone.utc)
    action(local,rid,1,"schedule",due_at=(stamp+timedelta(hours=2)).isoformat()).raise_for_status()
    msg = records(local, "todo_lookup", todo_status="快到期")
    assert "24小时内到期" in msg and rid[-6:] in msg and "负责人" in msg
    action(local,rid,2,"schedule",due_at=(stamp+timedelta(days=3)).isoformat()).raise_for_status()
    assert not local.get(FH+"/tasks?reminder_state=soon").json()["items"]
    assert action(local,rid,3,"assign",assignee_id="T001").status_code == 409
    action(local,rid,3,"assign",assignee_id="T002").raise_for_status()
    assert action(local,rid,4,"complete").status_code == 404
    h = local.get(f"{FH}/tasks/{rid}/timeline", headers=auth("T002")).json()["followups"]
    assert h[1]["previous_due_at"] == h[0]["due_at"]
    assert (h[2]["actor_id"],h[2]["assignee_id"],h[2]["revision"]) == ("T001","T002",4)


def test_manual_release_rechecks_latest_values(local,tmp_path):
    rid = warning(local)
    confirm(local,rid).raise_for_status()
    path = f"{FH}/tasks/{rid}/reassessment"
    assert not local.get(path).json()["eligible"]
    def improve(row):
        row.update(missing_fields=[])
        for c in row["courses"]:
            c.update(score=85, passed=True)
        for a in row["attendance"]:
            a.update(absence_count=0)
    change(tmp_path,improve)
    ref = local.get(path).json()["evidence_ref"]
    assert ref and action(local,rid,1,"release",evidence_ref="stale").status_code == 409
    action(local,rid,1,"release",evidence_ref=ref).raise_for_status()
    assert local.get(f"{FH}/tasks/{rid}/timeline").json()["released"]
    assert local.get(FH+"/inbox").json()["items"][0]["released"]
    history = records(local,"warning_lookup",student_ref="S001")
    assert "缺勤次数8" in history and "已解除" in history
    change(tmp_path, lambda row: row["attendance"][0].update(absence_count=7))
    fresh = local.post(XH+"/analyze",json=request_body("S001","new-event")).json()
    assert fresh["warning"]["triggered"] and fresh["warning"]["record_id"] != rid


def test_external_reassessment_and_dedup(local):
    def post(payload):
        return local.post(FH+"/decisions",headers={"Authorization":"Bearer test-pc"},json=payload)
    payload = decision()
    rid = post(payload).json()["record_id"]
    assert post(dict(payload,request_id="other",term="2026-2")).json()["record_id"] == rid
    confirm(local,rid).raise_for_status()
    assert post(dict(payload,request_id="bad",facts=[dict(payload["facts"][0],actual_value=0)])).status_code==422
    miss = dict(payload,request_id="clear",status="miss",warning_level="none",triggered=False,
                facts=[dict(payload["facts"][0],actual_value=0,decision="miss")])
    ref = post(miss).json()["record_id"]
    assert local.get(f"{FH}/tasks/{rid}/reassessment").json()["evidence_ref"] == ref
    assert post(dict(payload,request_id="recurrence")).json()["record_id"] != rid
    assert action(local,rid,1,"release",evidence_ref=ref).status_code == 409


def test_external_clearance_and_source_isolation(local):
    def push(source, payload):
        secret = {"pengcheng":"test-pc","wendian":"test-wd"}[source]
        return local.post(FH+"/decisions", headers={"Authorization":"Bearer "+secret},
                          json=dict(payload,checked_by=source))
    hit = decision()
    rid = push("pengcheng",hit).json()["record_id"]
    confirm(local,rid).raise_for_status()
    miss = dict(hit, request_id="review2",status="miss",warning_level="none",triggered=False,
                facts=[dict(hit["facts"][0],decision="miss",actual_value=0)])
    wrong = push("wendian",miss).json()["record_id"]
    assert action(local,rid,1,"release",evidence_ref=wrong).status_code == 409
    ref = push("pengcheng",miss).json()["record_id"]
    action(local,rid,1,"release",evidence_ref=ref).raise_for_status()
    assert local.get(f"{FH}/tasks/{rid}/timeline").json()["released"]


def test_adjacent_terms_and_credit_change(local,tmp_path):
    p = tmp_path / "students.json"
    data = json.loads(p.read_text(encoding="utf8"))
    previous = dict(data["terms"][0],term="2026-1",credits=dict(earned_credits=35,expected_credits=40))
    data["terms"].append(previous)
    p.write_text(json.dumps(data),encoding="utf8")
    query = dict(term="2026-2",compare_term="2026-spring",student_ids=["S001"])
    item, = local.post(XH+"/support",json=query).json()["items"]
    assert item["comparison"]["change"]["earned_credits"] == 13
    assert item["comparison"]["change"]["expected_credits"] == 20
    assert item["comparison"]["change"]["gpa"] is None


def test_repeated_courses_unknown_and_unavailable_fields(local,tmp_path):
    change(tmp_path,lambda r:r["courses"][0].update(score=None, passed=None))
    row, = local.post(XH+"/support",json=dict(term="2026-2",student_ids=["S001"])).json()["items"]
    assert row["academic_term_fact"]["average_score"] is None
    assert row["failed_course_count"] is None
    assert any(f.get("is_lower_bound") for f in row["assessment"]["conditions"])


def test_parallel_cross_request_and_rejection(local):
    def submit(i):
        return local.post(FH+"/decisions",headers={"Authorization":"Bearer test-pc"},
                          json=dict(decision(),request_id=f"case{i}")).json()["record_id"]
    with ThreadPoolExecutor(4) as pool:
        ids = list(pool.map(submit,range(4)))
    assert len(set(ids)) == 1
    path = FH+"/inbox/"+ids[0]+"/review"
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda outcome:local.post(path,json=dict(outcome=outcome)),
                                ["confirmed","rejected"]))
    assert sorted(r.status_code for r in results) == [200,409]
    tasks = local.get(FH+"/tasks").json()["items"]
    assert len(tasks) == int(results[0].status_code == 200)
