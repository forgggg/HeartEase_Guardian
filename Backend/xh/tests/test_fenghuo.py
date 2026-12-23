import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
from threading import Barrier
from xml.sax.saxutils import escape
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.config import Settings, settings
from app.domain import fenghuo_draft
from app.main import app
from app.storage.assessment_store import JsonAssessmentStore
from conftest import ACCESS, auth, request_body


@pytest.fixture
def fenghuo_client(tmp_path):
    current = Settings(var_dir=tmp_path, academic_data_mode="mock", fenghuo_access_tokens=ACCESS)
    app.dependency_overrides[settings] = lambda: current
    try:
        with TestClient(app, headers=auth("T001")) as client:
            yield client, current
    finally:
        app.dependency_overrides.pop(settings, None)


@pytest.mark.parametrize(
    ("student_id", "status", "triggered"),
    [("S001", "hit", True), ("S002", "miss", False), ("S003", "insufficient_data", None)],
)
def test_local_detection_and_snapshot(fenghuo_client, student_id, status, triggered):
    client, _ = fenghuo_client
    response = client.post("/api/v1/agents/academic/analyze", json=request_body(student_id))
    assert response.status_code == 200
    warning = response.json()["warning"]
    assert warning["status"] == status
    assert warning["triggered"] is triggered
    assert warning["ruleset_version"] == "integration-demo-v1"
    assert any(item["status"] == status for item in warning["rule_decisions"])
    path = f"/api/v1/agents/fenghuo/warnings/{warning['record_id']}"
    assert client.get(path, params={"counselor_id": "T999"}).status_code == 403
    assert client.get(path).json()["warning"] == warning


@pytest.mark.parametrize("available", [True, False])
def test_profile_reports_embedded_warning(fenghuo_client, available):
    client, current = fenghuo_client
    if not available:
        current.fenghuo_rules_file = current.var_dir / "missing.json"
    response = client.post(
        "/api/v1/agents/academic/profile", json={"counselor_id": "T001", "student_ref": "S001"},
    )
    assert response.status_code == 200
    profile = response.json()
    assert profile["term"] == "2026-autumn"
    warning = profile["warning"]
    assert warning["status"] == ("hit" if available else "unavailable")
    if available:
        saved = client.get(f"/api/v1/agents/fenghuo/warnings/{warning['record_id']}")
        assert saved.json()["warning"] == warning


@pytest.mark.parametrize("focus", ["attendance", "grades"])
def test_student_query_combines_academic_data_and_warning(fenghuo_client, focus):
    client, _ = fenghuo_client
    request = request_body("S004")
    request["focus"] = [focus]
    request["options"]["run_warning_detection"] = False
    analysis = client.post("/api/v1/agents/academic/analyze", json=request)
    profile = client.post(
        "/api/v1/agents/academic/profile", json={"counselor_id": "T001", "student_ref": "S004"},
    )
    assert analysis.status_code == profile.status_code == 200
    assert analysis.json()["data_snapshot"]["indicators"]["failed_course_count"] == 0
    assert profile.json()["indicators"]["absence_count"] == 5
    for result in (analysis.json(), profile.json()):
        assert result["warning"]["triggered_rules"] == ["FH_DEMO_002"]
        assert "待辅导员复核" in result["warning_summary"]
        assert "累计缺勤 5次" in result["warning_summary"]


@pytest.mark.parametrize(
    ("student_id", "status"),
    [("S001", "hit"), ("S002", "miss"), ("S003", "insufficient_data")],
)
def test_legacy_mock_mode_uses_same_rules_for_profile_and_analysis(fenghuo_client, student_id, status):
    client, current = fenghuo_client
    current.fenghuo_mode = "mock"
    analysis = client.post("/api/v1/agents/academic/analyze", json=request_body(student_id))
    profile = client.post(
        "/api/v1/agents/academic/profile", json={"counselor_id": "T001", "student_ref": student_id},
    )
    assert analysis.status_code == profile.status_code == 200
    for result in (analysis.json(), profile.json()):
        assert result["warning"]["status"] == status
        assert result["warning"]["ruleset_version"] == "integration-demo-v1"


@pytest.mark.parametrize("other_student", ["S001", "S002"])
def test_concurrent_analysis_requests_share_warning_or_conflict(fenghuo_client, monkeypatch, other_student):
    client, current = fenghuo_client
    barrier = Barrier(2)
    original_read = JsonAssessmentStore.get_by_request_id

    def wait_after_read(store, request_id):
        response = original_read(store, request_id)
        barrier.wait(timeout=5)
        return response

    monkeypatch.setattr(JsonAssessmentStore, "get_by_request_id", wait_after_read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda student_id: client.post("/api/v1/agents/academic/analyze", json=request_body(student_id)),
            ["S001", other_student],
        ))
    warnings = [result.json()["warning"] for result in results if result.status_code == 200]
    if other_student == "S001":
        assert [result.status_code for result in results] == [200, 200]
        assert warnings[0] == warnings[1]
    else:
        assert sorted(result.status_code for result in results) == [200, 409]
        assert next(result.json()["code"] for result in results if result.status_code == 409) == "REQUEST_ID_CONFLICT"
    with closing(sqlite3.connect(current.var_dir / "fenghuo.sqlite3")) as database:
        stored = database.execute("SELECT record_id FROM warnings").fetchall()
    assert stored == [(warnings[0]["record_id"],)]


@pytest.mark.parametrize(("student_id", "expected"), [("S001", 200), ("S002", 404), ("S003", 404)])
def test_mock_counselor_scope_applies_to_lookup_and_review(fenghuo_client, student_id, expected):
    client, _ = fenghuo_client
    analysis = client.post("/api/v1/agents/academic/analyze", json=request_body(student_id))
    assert analysis.status_code == 200
    record_id = analysis.json()["warning"]["record_id"]
    path = f"/api/v1/agents/fenghuo/warnings/{record_id}"
    assert client.get(path, headers=auth("T002")).status_code == expected
    assert client.post(path + "/review", json={"outcome": "confirmed"}, headers=auth("T002")).status_code == expected


@pytest.mark.parametrize("outcome", ["confirmed", "rejected"])
def test_review_is_persisted_and_cannot_be_overwritten(fenghuo_client, outcome):
    client, _ = fenghuo_client
    result = client.post("/api/v1/agents/academic/analyze", json=request_body()).json()["warning"]
    path = f"/api/v1/agents/fenghuo/warnings/{result['record_id']}"
    review = {"outcome": outcome, "note": "已核对"}
    assert client.post(path + "/review", json={**review, "counselor_id": "T999"}).status_code == 422
    response = client.post(path + "/review", json=review)
    assert response.status_code == 200
    assert response.json()["review"] == {**review, "counselor_id": "T001"}
    assert response.json()["reviewed_at"]
    assert client.post(path + "/review", json=review).json() == response.json()
    assert client.post(path + "/review", json={**review, "note": "改写"}).status_code == 409
    assert client.get(path).json() == response.json()


RULES_PATH = "/api/v1/agents/fenghuo/rules"
ADMIN = auth("fenghuo_admin_001")


def word_fixture(*paragraphs):
    result = BytesIO()
    body = "".join(f"<w:p><w:r><w:t>{escape(line)}</w:t></w:r></w:p>" for line in paragraphs)
    with ZipFile(result, "w") as document:
        document.writestr("word/document.xml", (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{body}</w:body></w:document>"
        ))
    return result.getvalue()


def upload(client, *paragraphs, headers=ADMIN):
    return client.post(
        f"{RULES_PATH}/drafts", headers=headers, params={"filename": "学业预警办法.docx"},
        content=word_fixture(*paragraphs),
    )


def test_policy_upload_preview_publish_and_detect(fenghuo_client):
    client, _ = fenghuo_client
    assert upload(client, "无权限", headers={"X-User-Id": "teacher_001"}).status_code == 403
    response = upload(
        client, "学业预警管理办法（模拟）",
        "第一条 2026-autumn学期，累计缺勤达到5次，发出高等级学业预警。",
        "第二条 未通过课程达到2门，记为高等级预警。",
    )
    assert response.status_code == 201
    draft = response.json()
    path = f"{RULES_PATH}/drafts/{draft['draft_id']}"
    assert draft["clauses"][0]["locator"] == "第 2 段"
    assert draft["ruleset"]["rules"][0]["terms"] == ["2026-autumn"]
    assert client.get(path, headers=ADMIN).json() == draft
    assert client.get(f"{RULES_PATH}/active", headers=ADMIN).json() is None
    for student, expected in [("S001", "hit"), ("S002", "miss"), ("S003", "insufficient_data")]:
        preview = client.get(
            path + "/preview", headers=ADMIN, params={"student_id": student, "term": "2026-autumn"},
        )
        assert preview.json()["status"] == expected
        assert preview.json()["record_id"] is None
    assert client.post(path + "/publish", headers=ADMIN, json={"confirmed": False}).status_code == 422
    assert client.post(path + "/publish", json={"confirmed": True}).status_code == 403
    published = client.post(path + "/publish", headers=ADMIN, json={"confirmed": True})
    assert published.status_code == 200
    assert published.json()["ruleset"] == draft["ruleset"]
    assert client.get(f"{RULES_PATH}/active", headers=ADMIN).json() == published.json()
    assert client.post(path + "/publish", headers=ADMIN, json={"confirmed": True}).json() == published.json()

    for student, expected, actual_absences in [
        ("S001", "hit", 8), ("S002", "miss", 0), ("S003", "insufficient_data", None), ("S004", "hit", 5),
    ]:
        analysis = client.post("/api/v1/agents/academic/analyze", json=request_body(student, f"published-{student}"))
        profile = client.post(
            "/api/v1/agents/academic/profile", json={"counselor_id": "T001", "student_ref": student},
        )
        for result in (analysis, profile):
            assert result.status_code == 200
            warning = result.json()["warning"]
            assert warning["status"] == expected
            assert warning["ruleset_version"] == draft["ruleset"]["version"]
            attendance = warning["rule_decisions"][0]
            assert attendance["actual_value"] == actual_absences
            assert attendance["rule"]["threshold"] == 5
            assert attendance["rule"]["source_locator"] == "第 2 段"
            if student == "S004":
                assert warning["triggered_rules"] == [attendance["rule"]["rule_id"]]
                assert warning["rule_decisions"][1]["status"] == "miss"


def test_publishing_new_threshold_preserves_previous_warning_and_review(fenghuo_client):
    client, _ = fenghuo_client
    before = client.post("/api/v1/agents/academic/analyze", json=request_body()).json()["warning"]
    record_path = f"/api/v1/agents/fenghuo/warnings/{before['record_id']}"
    review = {"outcome": "confirmed"}
    assert client.post(record_path + "/review", json=review).status_code == 200

    draft = upload(client, "累计缺勤达到9次，发出高等级学业预警。").json()
    path = f"{RULES_PATH}/drafts/{draft['draft_id']}/publish"
    assert client.post(path, headers=ADMIN, json={"confirmed": True}).status_code == 200
    after = client.post(
        "/api/v1/agents/academic/analyze", json=request_body("S001", "after-publish"),
    ).json()["warning"]
    assert after["status"] == "miss"
    assert after["record_id"] != before["record_id"]
    assert after["ruleset_version"] == draft["ruleset"]["version"]
    record = client.get(record_path).json()
    assert record["warning"] == before
    assert record["review"]["outcome"] == "confirmed"


@pytest.mark.parametrize("clause", [
    "累计缺勤达到5门，发出高等级学业预警。",
    "累计缺勤达到5次且未通过课程达到2门，发出高等级学业预警。",
])
def test_unsupported_clause_blocks_publication(fenghuo_client, clause):
    client, _ = fenghuo_client
    draft = upload(client, "累计缺勤达到5次，记为高等级预警。", clause).json()
    assert draft["clauses"][1]["issue"]
    assert draft["ruleset"] is None
    response = client.post(
        f"{RULES_PATH}/drafts/{draft['draft_id']}/publish", headers=ADMIN, json={"confirmed": True},
    )
    assert response.status_code == 409
    assert client.get(f"{RULES_PATH}/active", headers=ADMIN).json() is None


def test_extracts_pdf_with_page_locator(fenghuo_client):
    client, _ = fenghuo_client
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=200)
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
        NameObject("/F1"): DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }),
    })})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 10 100 Td (Example policy) Tj ET")
    page.replace_contents(stream)
    result = BytesIO()
    writer.write(result)
    response = client.post(
        f"{RULES_PATH}/drafts", headers=ADMIN, params={"filename": "example.pdf"}, content=result.getvalue(),
    )
    assert response.status_code == 201
    assert response.json()["document"] == [{"locator": "第 1 页", "text": "Example policy"}]


def test_llm_transport_returns_grounded_candidate(fenghuo_client, monkeypatch):
    client, current = fenghuo_client
    current.fenghuo_extraction_mode = "llm"
    current.llm_api_key = "test-key"
    clause = "当学期累计缺勤至少五次时，按高等级学业预警处理。"
    candidate = {
        "part": 1, "excerpt": clause, "field": "absence_count", "unit": "次",
        "operator": ">=", "threshold": 5, "warning_level": "high", "terms": ["2026-autumn"],
    }
    finish_reason = "stop"

    def reply(request):
        assert request.url.path.endswith("/chat/completions")
        assert request.headers["Authorization"] == "Bearer test-key"
        payload = json.loads(request.content)
        assert payload["stream"] is True
        assert clause in payload["messages"][1]["content"]
        content = json.dumps({"candidates": [candidate]}, ensure_ascii=False)
        middle = len(content) // 2
        events = [
            {"choices": [{"delta": {"reasoning": "internal reasoning"}}]},
            {"choices": [{"delta": {"content": content[:middle]}}]},
            {"choices": [{"delta": {"content": content[middle:]}}]},
            {"choices": [{"delta": {}, "finish_reason": finish_reason}]},
            {"choices": [], "usage": {"completion_tokens": 10}},
        ]
        stream = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
        return httpx.Response(
            200, text=stream + "data: [DONE]\n\n", headers={"Content-Type": "text/event-stream"},
        )

    client_class = httpx.Client
    monkeypatch.setattr(fenghuo_draft.httpx, "Client", lambda **kw: client_class(transport=httpx.MockTransport(reply), **kw))
    response = upload(client, clause)
    assert response.status_code == 201
    assert response.json()["ruleset"]["rules"][0]["threshold"] == 5
    candidate["excerpt"] = "不在原文的摘录"
    response = upload(client, clause)
    assert response.json()["ruleset"] is None
    assert response.json()["clauses"][0]["issue"] == "摘录与原文位置不匹配"
    candidate["excerpt"] = clause
    finish_reason = "length"
    response = upload(client, clause)
    assert response.status_code == 502
    assert response.json()["code"] == "FENGHUO_LLM_FAILED"


BASE = "/api/v1/agents/fenghuo"
AUDITOR = auth("fenghuo_auditor_001")
VIEWER = auth("teacher_002")


def detect(client, student="S001", rid="case"):
    result = client.post("/api/v1/agents/academic/analyze", json=request_body(student, rid))
    assert result.status_code == 200
    return result.json()["warning"]["record_id"]


def test_cannot_supply_own_identity_or_reuse_service_credential(fenghuo_client):
    client, current = fenghuo_client
    rid = detect(client)
    current.academic_harness_token = current.fenghuo_access_tokens["T002"]
    path = f"{BASE}/warnings/{rid}"
    with TestClient(app) as anonymous:
        assert anonymous.get(path).status_code == 401
        assert anonymous.get(path, headers={"X-User-Id": "T001"}).status_code == 401
        assert anonymous.get(RULES_PATH + "/active", headers={"X-User-Id": "fenghuo_admin_001"}).status_code == 401
        assert anonymous.post("/api/v1/agents/academic/analyze", json=request_body()).status_code == 401
        assert anonymous.post("/api/v1/agents/academic/profile",
                              json={"counselor_id": "T001", "student_ref": "S001"}).status_code == 401
    assert client.get(path, headers=auth("T002")).status_code == 401
    assert client.get(path, params={"counselor_id": "T001"}).status_code == 403
    assert client.get(path, headers={"X-User-Id": "T001"}).status_code == 403
    assert client.post(path + "/review", json={"outcome": "confirmed", "counselor_id": "T001"}).status_code == 422
    assert client.post("/api/v1/agents/academic/profile", json={"counselor_id": "T002", "student_ref": "S001"}).status_code == 403
    current.fenghuo_access_tokens["T002"] = current.fenghuo_access_tokens["T001"]
    assert client.get(path).status_code == 401
    current.fenghuo_access_tokens.clear()
    assert client.get(path).status_code == 401
    current.app_env = "prod"
    assert client.get(path).status_code == 404


def test_queue_is_scoped_and_role_revocation_is_immediate(fenghuo_client):
    client, config = fenghuo_client
    first = detect(client, "S001", "first")
    second = detect(client, "S004", "second")
    miss = detect(client, "S002", "miss")
    queue = BASE + "/warnings"
    data = client.get(queue, params={"limit": 1}).json()
    assert [i["record_id"] for i in data["items"]] == [second]
    assert data["next_before"] == second
    assert client.get(queue, params={"before": second}).json()["items"][0]["record_id"] == first
    limited = client.get(queue, headers=auth("T002"))
    assert second not in limited.text and first in limited.text and miss not in limited.text
    assert client.get(queue, params={"before": second}, headers=auth("T002")).status_code == 404
    for headers in (ADMIN, AUDITOR):
        assert client.get(queue, headers=headers).status_code == 403
        assert client.get(queue + "/" + first, headers=headers).status_code == 403
    assert client.get(BASE + "/audit").status_code == 403
    assert client.get(BASE + "/audit", headers=ADMIN).status_code == 403
    assert client.get(RULES_PATH + "/active", headers=AUDITOR).status_code == 403
    body = {"outcome": "confirmed"}
    assert client.post(f"{queue}/{miss}/review", json=body).status_code == 409
    path = f"{queue}/{first}/review"
    users = json.loads(config.fenghuo_mock_identity_file.read_text())
    config.fenghuo_mock_identity_file = config.var_dir / "actors.json"
    users["users"]["T001"]["permissions"] = []
    config.fenghuo_mock_identity_file.write_text(json.dumps(users))
    assert client.get(queue + "/" + first).status_code == 200
    assert client.post(path, json=body).status_code == 403
    users["users"]["T001"]["active"] = False
    config.fenghuo_mock_identity_file.write_text(json.dumps(users))
    assert client.get(queue).status_code == 403
    assert client.post(path, json=body, headers=auth("T002")).status_code == 200
    data = json.loads(config.data_file.read_text())
    data["counselor_scopes"] = []
    config.data_file = config.var_dir / "revoked.json"
    config.data_file.write_text(json.dumps(data))
    assert client.post(path, json=body, headers=auth("T002")).status_code == 404
    assert client.get(queue, params={"state": "confirmed"}, headers=auth("T002")).json()["items"] == []


def test_review_atomicity_note_privacy_and_audit_cursor(fenghuo_client):
    client, current = fenghuo_client
    rid = detect(client)
    path = f"{BASE}/warnings/{rid}"
    barrier = Barrier(2)

    def decide(value):
        barrier.wait(timeout=5)
        return client.post(path + "/review", json={"outcome": value, "note": "private-contact@example.org"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(decide, ("confirmed", "rejected")))
    assert sorted(r.status_code for r in responses) == [200, 409]
    success = next(r for r in responses if r.status_code == 200)
    decision = success.json()["review"]
    replay = client.post(path + "/review", json={"outcome": decision["outcome"], "note": decision["note"]})
    assert replay.json() == success.json()
    assert decision["note"] not in client.get(path, headers=auth("T002")).text
    assert client.get(f"{BASE}/warnings").json()["items"] == []
    assert client.get(f"{BASE}/warnings", params={"state": decision["outcome"]}).json()["items"][0]["record_id"] == rid
    response = client.get(BASE + "/audit", headers=AUDITOR, params={"target": rid})
    assert "no-store" in response.headers["cache-control"]
    assert not any(s in response.text for s in (decision["note"], "S001", "test-review-first", "student_id"))
    events = [r for r in response.json()["events"] if r["action"] == "review_warning"]
    assert [e["outcome"] for e in events] == ["replayed", "WARNING_ALREADY_REVIEWED", decision["outcome"]]
    assert events[-1]["request_id"] == success.headers["x-request-id"]
    assert all(e["actor"] == "T001" and e["policy_version"] == "mock-fenghuo-v1" for e in events)
    page = client.get(BASE + "/audit", headers=AUDITOR, params={"limit": 1}).json()
    older = client.get(BASE + "/audit", headers=AUDITOR, params={"before": page["next_before"]}).json()
    assert older["events"][0]["id"] < page["events"][0]["id"]
    with closing(sqlite3.connect(current.var_dir / "audit/fenghuo.sqlite3")) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("DELETE FROM events")


def test_audit_failure_rolls_back_review_and_publication(fenghuo_client, monkeypatch):
    from app.storage.fenghuo_audit import Event

    client, _ = fenghuo_client
    rid = detect(client)
    draft = upload(client, "累计缺勤达到9次，发出高等级学业预警。").json()
    path = f"{BASE}/warnings/{rid}"
    publication = f"{RULES_PATH}/drafts/{draft['draft_id']}/publish"
    with monkeypatch.context() as patch:
        def offline(*_args):
            raise sqlite3.OperationalError("unavailable")

        patch.setattr(Event, "_append", offline)
        assert client.post(path + "/review", json={"outcome": "confirmed"}).status_code == 503
        assert client.post(publication, headers=ADMIN, json={"confirmed": True}).status_code == 503
        assert client.get(path).status_code == 503
    assert client.get(path).json()["review"] is None
    assert client.get(RULES_PATH + "/active", headers=ADMIN).json() is None
    for _ in range(2):
        assert client.post(publication, headers=ADMIN, json={"confirmed": True}).status_code == 200
    events = client.get(BASE + "/audit", headers=AUDITOR, params={"target": draft["draft_id"]}).json()["events"]
    assert [e["outcome"] for e in events] == ["replayed", "published", "created"]
    assert all(e["actor"] == "fenghuo_admin_001" and e["version"] == draft["ruleset"]["version"] for e in events)


def test_rule_drift_never_issues_a_warning(fenghuo_client):
    client, config = fenghuo_client
    rules = json.loads(config.fenghuo_rules_file.read_text())
    rules["rules"][0]["threshold"] = 1
    config.fenghuo_rules_file = config.var_dir / "bad-rules.json"
    config.fenghuo_rules_file.write_text(json.dumps(rules))
    warning = client.post("/api/v1/agents/academic/analyze", json=request_body()).json()["warning"]
    assert warning["status"] == "unavailable" and warning["record_id"] is None


def test_published_rules_keep_their_own_locator_and_protected_history(fenghuo_client):
    client, config = fenghuo_client
    config.academic_harness_token = SecretStr("backend-only")
    config.academic_current_term = "2026-autumn"
    draft = upload(client, "累计缺勤达到7次，发出高等级学业预警。").json()
    path = f"{RULES_PATH}/drafts/{draft['draft_id']}/publish"
    assert client.post(path, headers=ADMIN, json={"confirmed": True}).status_code == 200
    rid = detect(client)
    assert client.post(f"{BASE}/warnings/{rid}/review", json={"outcome": "rejected", "note": "private"}).status_code == 200
    for purpose in ("risk", "history"):
        res = client.post("/internal/v1/academic/fenghuo", headers={"Authorization": "Bearer backend-only"},
                          json={"request_id": "f"*32, "purpose": purpose, "student_id": "S001", "counselor_id": "T001"})
        data = res.json()
        if purpose == "history":
            data = data["records"][0]
            assert data["review"] == "rejected"
        assert data["signal"]["version"] == draft["ruleset"]["version"]
        assert data["signal"]["conditions"][0]["locator"] == "第 1 段"
        assert "private" not in res.text and draft["filename"] not in res.text
    events = client.get(BASE + "/audit", headers=AUDITOR, params={"target": "f"*32}).json()["events"]
    assert {e["action"] for e in events} == {"fenghuo.risk", "fenghuo.history"}
    assert all(e["actor"] == "T001" for e in events)


def test_unauthorized_and_invalid_events_never_echo_input(fenghuo_client):
    client, _ = fenghuo_client
    rid = detect(client)
    path = f"{BASE}/warnings/{rid}/review"
    invalid = client.post(path, json={"outcome": "unknown", "note": "sensitive@example.org"})
    assert invalid.status_code == 422 and "sensitive" not in invalid.text
    denied = client.post(path, headers=VIEWER, json={"outcome": "rejected"})
    assert denied.status_code == 403
    log = client.get(BASE + "/audit", headers=AUDITOR, params={"target": rid})
    events = {event["request_id"]: event for event in log.json()["events"]}
    assert events[denied.headers["X-Request-Id"]]["outcome"] == "ACCESS_DENIED"
    assert events[invalid.headers["X-Request-Id"]]["outcome"] == "INVALID_REQUEST"
    assert "sensitive" not in log.text


def test_published_document_tamper_stops_new_decisions_but_preserves_history(fenghuo_client):
    client, config = fenghuo_client
    draft = upload(client, "累计缺勤达到7次，发出高等级学业预警。").json()
    path = f"{RULES_PATH}/drafts/{draft['draft_id']}/publish"
    assert client.post(path, headers=ADMIN, json={"confirmed": True}).status_code == 200
    rid = detect(client)
    with closing(sqlite3.connect(config.var_dir / "fenghuo_rules.sqlite3")) as db, db:
        db.execute("UPDATE drafts SET document=json_set(document, '$.document[0].text', '替换后的原文')")
    assert client.post(path, headers=ADMIN, json={"confirmed": True}).status_code == 409
    response = client.post("/api/v1/agents/academic/analyze", json=request_body("S001", "after-drift"))
    assert response.json()["warning"]["status"] == "unavailable"
    assert client.get(f"{BASE}/warnings/{rid}").json()["warning"]["status"] == "hit"


def test_review_grant_is_rechecked_inside_write_transaction(fenghuo_client, monkeypatch):
    from app.storage.warning_store import WarningStore

    client, config = fenghuo_client
    record = detect(client, "S001", "grant-race")
    path = f"{BASE}/warnings/{record}/review"
    users = json.loads(config.fenghuo_mock_identity_file.read_text())
    config.fenghuo_mock_identity_file = config.var_dir / "race.json"
    config.fenghuo_mock_identity_file.write_text(json.dumps(users))
    original = WarningStore.review

    def revoke_then_write(self, *args):
        users["users"]["T001"]["permissions"] = []
        config.fenghuo_mock_identity_file.write_text(json.dumps(users))
        return original(self, *args)

    monkeypatch.setattr(WarningStore, "review", revoke_then_write)
    assert client.post(path, json={"outcome": "confirmed"}).status_code == 403
    response = client.get(f"{BASE}/warnings/{record}")
    assert response.status_code == 200 and response.json().get("review") is None
