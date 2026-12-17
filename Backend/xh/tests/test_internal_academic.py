import json

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.main import app

PREFIX = "/internal/v1/academic"
AUTH = {"Authorization": "Bearer internal-test-token"}
ACTOR = {"counselor_id": "T001", "request_id": "chat-test"}


@pytest.fixture
def internal(tmp_path):
    config = Settings(
        _env_file=None, academic_data_mode="mock", academic_harness_token="internal-test-token",
        academic_current_term="2026-autumn", academic_previous_term="2026-spring",
        var_dir=tmp_path / "work", mock_identity_file=tmp_path / "missing-identity.json",
    )
    data = json.loads(config.data_file.read_text())
    for student in data["students"][:3]:
        student["name"] = "张晨"
    data["counselor_scopes"] = [
        {"counselor_id": "T001", "student_id": sid, "active": True} for sid in ("S001", "S002")
    ]
    config.data_file = tmp_path / "fixtures.json"
    config.data_file.write_text(json.dumps(data))
    app.dependency_overrides[settings] = lambda: config
    try:
        with TestClient(app) as client:
            yield client, config, data
    finally:
        app.dependency_overrides.pop(settings, None)


def test_internal_service_auth_and_scoped_resolution(internal):
    client, config, _ = internal
    body = {**ACTOR, "student_ref": "张晨"}
    assert client.post(f"{PREFIX}/resolve", json=body).status_code == 401
    auth = client.post(f"{PREFIX}/resolve", headers=AUTH, json=body)
    assert auth.json() == {"student_ids": ["S001", "S002"]}
    blocked = client.post(f"{PREFIX}/overview", headers=AUTH, json={**ACTOR, "student_id": "S003"})
    assert blocked.status_code == 404
    verification = client.post(f"{PREFIX}/visibility", headers=AUTH, json={
        **ACTOR, "student_ids": ["S001", "S003", "S404"],
    })
    assert verification.json() == {"student_ids": ["S001"]}
    config.app_env = "prod"
    assert client.post(f"{PREFIX}/resolve", headers=AUTH, json=body).status_code == 404


def test_overview_reads_current_data_without_writing_warnings(internal):
    client, config, data = internal
    request = {**ACTOR, "student_id": "S001", "period": "current"}
    response = client.post(f"{PREFIX}/overview", headers=AUTH, json=request)
    assert response.status_code == 200
    before = response.json()
    assert before["period_matches"]
    assert before["term"] == "2026-autumn"
    assert before["source_kind"] == "mock"
    assert before["name"] == "张*"

    data["terms"][0]["courses"][0]["score"] = 99
    config.data_file.write_text(json.dumps(data))
    after = client.post(f"{PREFIX}/overview", headers=AUTH, json=request).json()
    assert after["average_score"] > before["average_score"]

    previous = client.post(f"{PREFIX}/overview", headers=AUTH, json={**request, "period": "previous"}).json()
    assert previous["requested_term"] == "2026-spring"
    assert not previous["period_matches"]
    assert previous["term"] == "2026-autumn"
    assert not config.var_dir.exists()


def test_internal_profile_is_scoped_and_contains_no_grades(internal):
    client, config, data = internal
    url = f"{PREFIX}/profile"
    body = {**ACTOR, "student_id": "S001"}
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, headers=AUTH, json={**body, "student_id": "S003"}).status_code == 404
    assert client.post(url, headers=AUTH, json={**body, "counselor_id": "T002"}).status_code == 404
    student = next(s for s in data["students"] if s["student_id"] == "S001")
    response = client.post(url, headers=AUTH, json=body)
    assert response.status_code == 200
    assert response.json() == {k: student.get(k) or "" for k in ("student_id", "major", "class_name")}
    config.app_env = "prod"
    assert client.post(url, headers=AUTH, json=body).status_code == 404
