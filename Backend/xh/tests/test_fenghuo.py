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
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.config import Settings, settings
from app.domain import fenghuo_draft
from app.main import app
from app.storage.assessment_store import JsonAssessmentStore
from conftest import request_body


@pytest.fixture
def fenghuo_client(tmp_path):
    current = Settings(var_dir=tmp_path, academic_data_mode="mock")
    app.dependency_overrides[settings] = lambda: current
    try:
        with TestClient(app) as client:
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
    assert client.get(path, params={"counselor_id": "T001"}).json()["warning"] == warning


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
        saved = client.get(f"/api/v1/agents/fenghuo/warnings/{warning['record_id']}", params={"counselor_id": "T001"})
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


@pytest.mark.parametrize(("student_id", "expected"), [("S001", 200), ("S002", 403), ("S003", 403)])
def test_mock_counselor_scope_applies_to_lookup_and_review(fenghuo_client, student_id, expected):
    client, _ = fenghuo_client
    analysis = client.post("/api/v1/agents/academic/analyze", json=request_body(student_id))
    assert analysis.status_code == 200
    record_id = analysis.json()["warning"]["record_id"]
    path = f"/api/v1/agents/fenghuo/warnings/{record_id}"
    assert client.get(path, params={"counselor_id": "T002"}).status_code == expected
    review = {"counselor_id": "T002", "outcome": "confirmed"}
    assert client.post(path + "/review", json=review).status_code == expected


@pytest.mark.parametrize("outcome", ["confirmed", "rejected"])
def test_review_is_persisted_and_cannot_be_overwritten(fenghuo_client, outcome):
    client, _ = fenghuo_client
    result = client.post("/api/v1/agents/academic/analyze", json=request_body()).json()["warning"]
    path = f"/api/v1/agents/fenghuo/warnings/{result['record_id']}"
    review = {"counselor_id": "T001", "outcome": outcome, "note": "已核对"}
    assert client.post(path + "/review", json={**review, "counselor_id": "T999"}).status_code == 403
    response = client.post(path + "/review", json=review)
    assert response.status_code == 200
    assert response.json()["review"] == review
    assert response.json()["reviewed_at"]
    assert client.post(path + "/review", json=review).json() == response.json()
    assert client.post(path + "/review", json={**review, "note": "改写"}).status_code == 409
    assert client.get(path, params={"counselor_id": "T001"}).json() == response.json()


RULES_PATH = "/api/v1/agents/fenghuo/rules"
ADMIN = {"X-User-Id": "fenghuo_admin_001"}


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
    review = {"counselor_id": "T001", "outcome": "confirmed"}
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
    record = client.get(record_path, params={"counselor_id": "T001"}).json()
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
