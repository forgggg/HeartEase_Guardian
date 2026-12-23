from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from app import career_recommendations
from app.alumni.data import AlumniDataError
from app.config import settings
from app.data import source
from app.errors import AppError
from app.main import app


@pytest.fixture
def client(monkeypatch):
    for key, value in {
        "APP_ENV": "dev",
        "DATA_MODE": "mock",
        "IDENTITY_MODE": "mock",
        "RECRUITMENT_BACKEND": "mock",
        "RECRUITMENT_AS_OF": "2026-05-01",
    }.items():
        monkeypatch.setenv(key, value)
    settings.cache_clear()
    try:
        with TestClient(app, headers={"X-User-Id": "teacher_001"}) as test_client:
            yield test_client
    finally:
        settings.cache_clear()


def test_recommendation_reads_one_profile_and_links_advice_to_returned_evidence(client, monkeypatch):
    read_profile = source.profile
    reads = []

    def observe_profile(student_id):
        reads.append(student_id)
        return read_profile(student_id)

    monkeypatch.setattr(source, "profile", observe_profile)
    response = client.post(
        "/v1/career/recommendations",
        json={"student_id": "202210700001"},
        headers={"X-Request-Id": "mvp-test"},
    )
    assert response.status_code == 200, response.text
    assert reads == ["202210700001"]
    result = response.json()
    assert result["status"] == "complete"
    assert result["request_id"] == "mvp-test"
    assert result["as_of"] == "2026-05-01"
    assert result["profile"]["preferences"]["city_ids"] == ["610100"]
    assert "phone" not in result["profile"]
    assert result["alumni"]["status"] == "ok"
    assert any(
        destination["position"] == "Java 后端开发工程师"
        for case in result["alumni"]["cases"].values()
        for destination in case["destinations"]
    )
    assert all("name" not in case for case in result["alumni"]["cases"].values())
    recruitment = result["recruitment"]
    assert (recruitment["eligible_company_count"], recruitment["eligible_job_count"]) == (1, 2)
    assert [job["match"]["job"]["job_id"] for job in recruitment["ranked_jobs"]] == ["job_002", "job_001"]
    assert all(job["evidence_case_ids"] for job in recruitment["ranked_jobs"])
    evidence_ids = {
        "profile": {result["profile"]["profile_id"]},
        "case": set(result["alumni"]["cases"]),
        "job": {item["match"]["job"]["job_id"] for item in recruitment["ranked_jobs"]},
    }
    assert result["advice"]["status"] == "rule_based"
    assert all(
        ref["id"] in evidence_ids[ref["type"]]
        for item in result["advice"]["items"]
        for ref in item["source_refs"]
    )


def test_missing_certificate_is_reported_without_blocking_other_jobs(client):
    response = client.post("/v1/career/recommendations", json={"student_id": "202210700008"})
    assert response.status_code == 200
    result = response.json()
    assert result["profile"]["certificate_ids"] is None
    pending = {match["job"]["job_id"]: match for match in result["recruitment"]["pending_jobs"]}
    assert "certificate_ids" in pending["job_008"]["missing_fields"]
    assert pending["job_008"]["decision"] == "needs_confirmation"
    assert all(item["match"]["job"]["job_id"] != "job_008" for item in result["recruitment"]["ranked_jobs"])


def test_alumni_and_recruitment_start_independently(client, monkeypatch):
    both_started = Barrier(2, timeout=3)
    match_alumni = career_recommendations._match_alumni
    match_recruitment = career_recommendations._match_recruitment

    def alumni(*args):
        both_started.wait()
        return match_alumni(*args)

    def recruitment(*args):
        both_started.wait()
        return match_recruitment(*args)

    monkeypatch.setattr(career_recommendations, "_match_alumni", alumni)
    monkeypatch.setattr(career_recommendations, "_match_recruitment", recruitment)
    result = client.post("/v1/career/recommendations", json={"student_id": "202210700001"})
    assert result.status_code == 200
    assert result.json()["recruitment"]["ranked_jobs"][0]["evidence_case_ids"]


def test_unknown_city_does_not_use_hometown_for_alumni_matching(client):
    response = client.post("/v1/career/recommendations", json={"student_id": "202210700019"})
    assert response.status_code == 200
    result = response.json()
    assert result["profile"]["preferences"]["city_ids"] is None
    assert result["profile"]["preferences"]["role_ids"] is None
    assert result["alumni"]["cases"]
    assert all(
        part["score"] == 0 and "生源地" not in part["evidence"]
        for case in result["alumni"]["cases"].values()
        for part in case["dimensions"]
        if part["name"] == "地域意向"
    )


def test_recruitment_failure_keeps_alumni_evidence(client, monkeypatch):
    def unavailable(*args, **kwargs):
        raise AppError(503, "RECRUITMENT_UNAVAILABLE", "招聘数据暂不可用")

    monkeypatch.setattr(career_recommendations, "collect_matches", unavailable)
    response = client.post("/v1/career/recommendations", json={"student_id": "202210700001"})
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "partial"
    assert result["recruitment"]["status"] == "unavailable"
    assert result["recruitment"]["eligible_job_count"] is None
    assert result["alumni"]["cases"]


def test_alumni_failure_keeps_eligible_jobs_without_ranking_them(client, monkeypatch):
    def unavailable(*args, **kwargs):
        raise AlumniDataError("历届学生数据暂不可用")

    monkeypatch.setattr(career_recommendations, "similar_students", unavailable)
    response = client.post("/v1/career/recommendations", json={"student_id": "202210700001"})
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "partial"
    assert result["alumni"]["status"] == "unavailable"
    assert result["recruitment"]["eligible_job_count"] == 2
    assert len(result["recruitment"]["unranked_jobs"]) == 2
    assert result["recruitment"]["ranked_jobs"] == []


def test_recommendation_enforces_student_scope(client):
    response = client.post(
        "/v1/career/recommendations",
        json={"student_id": "202210700001"},
        headers={"X-User-Id": "teacher_002"},
    )
    assert response.status_code == 200
    response = client.post(
        "/v1/career/recommendations",
        json={"student_id": "202210700002"},
        headers={"X-User-Id": "student_001"},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN_STUDENT"


def test_internal_harness_requires_token_and_filters_same_name(client, monkeypatch):
    monkeypatch.setenv("CAREER_HARNESS_TOKEN", "pc-test-service")
    settings.cache_clear()
    students = source.all_students()
    # The third record has the same name and a class outside this counselor's scope.
    for index in (1, 2):
        students[index] = students[index].model_copy(update={"name": "张晨"})
    monkeypatch.setattr(source, "all_students", lambda: students)
    prefix = "/internal/v1/career"
    body = {"counselor_id": "teacher_003", "request_id": "internal-test", "student_ref": "张晨"}
    assert client.post(f"{prefix}/resolve", json=body).status_code == 401
    headers = {"Authorization": "Bearer pc-test-service"}
    result = client.post(f"{prefix}/resolve", headers=headers, json=body)
    assert result.status_code == 200
    assert result.json()["student_ids"] == ["202210700001", "202210700002"]
    assert result.json()["class_names"]["202210700001"]
    assert client.post(
        f"{prefix}/visibility", headers=headers, json={
            "counselor_id": "teacher_003", "request_id": "internal-test",
            "student_ids": ["202210700001", "202210700003"],
        },
    ).json()["student_ids"] == ["202210700001"]
    for student_id, status in (("202210700001", 200), ("202210700003", 403)):
        response = client.post(f"{prefix}/recommendations", headers=headers, json={
            "counselor_id": "teacher_003", "request_id": "internal-test", "student_id": student_id,
        })
        assert response.status_code == status
        if status == 200:
            data = response.json()
            assert data["request_id"] == "internal-test"
            assert set(data) >= {"profile", "alumni", "recruitment", "advice"}
    assert client.post(f"{prefix}/resolve", headers=headers, json={
        **body, "counselor_id": "student_001",
    }).status_code == 403


def test_roster_filters_by_service_scope_and_requested_ids(client, monkeypatch):
    monkeypatch.setenv("CAREER_HARNESS_TOKEN", "pc-test-service")
    settings.cache_clear()
    path = "/internal/v1/career/roster"
    headers = {"Authorization": "Bearer pc-test-service"}
    body = {"counselor_id": "teacher_003", "request_id": "roster-test",
            "student_ids": ["202210700001", "202210700001", "202210700003"]}
    assert client.post(path, json=body).status_code == 401
    assert client.post(path, headers=headers, json={**body, "counselor_id": "student_001"}).status_code == 403
    assert client.post(path, headers=headers, json={**body, "student_ids": []}).json() == []
    response = client.post(path, headers=headers, json=body)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    row, = response.json()
    assert set(row) == {"student_id", "name", "class_name"}
    assert row["student_id"] == "202210700001" and row["name"] == "张晨" and row["class_name"]


def test_counselor_display_requires_scope_and_only_returns_requested_contact(client, monkeypatch):
    monkeypatch.setenv("CAREER_HARNESS_TOKEN", "pc-test-service")
    settings.cache_clear()
    headers = {"Authorization": "Bearer pc-test-service"}
    body = {"counselor_id": "teacher_003", "request_id": "display-test", "student_id": "202210700001"}
    for action, extra in (("profile", {}), ("contacts", {"field": "phone"})):
        path = f"/internal/v1/career/{action}"
        query = {**body, **extra}
        assert client.post(path, json=query).status_code == 401
        for rejected in ({"counselor_id": "student_001"}, {"student_id": "202210700003"}):
            assert client.post(path, headers=headers, json={**query, **rejected}).status_code == 403
        response = client.post(path, headers=headers, json=query)
        assert response.status_code == 200
        data = response.json()
        if action == "profile":
            assert data["cities"] == ["西安市"] and "Java" in data["skills"]
            assert not {"phone", "email", "name", "hometown", "support"} & data.keys()
            assert (data["progress"]["earned"], data["progress"]["minimum"]) == (154, 160)
            assert "46 小时" in data["campus"]["志愿服务"]
            assert "已投递" in data["job_search"]["求职进度"]
            assert "2025-07" in data["internships"][0]
            other = client.post(path, headers=headers, json={**body, "student_id": "202210700002"})
            assert other.status_code == 200 and "campus" not in other.json()
        else:
            assert "no-store" in response.headers["cache-control"]
            assert data.keys() == {"student_id", "name", "class_name", "phone"}
            assert data["phone"] == source.profile(body["student_id"]).phone
    assert client.post(path, headers=headers, json={**body, "field": "all"}).status_code == 422
    support = client.post(path, headers=headers, json={**body, "field": "support"}).json()
    assert "support" in support and "phone" not in support and "email" not in support
    for field in ("email", "contacts", "profile"):
        query = {**body, "field": field}
        result = client.post(path, headers=headers, json=query).json()
        assert result["email"] == "gra****@example.com"
        assert ("support" in result) == (field == "profile")
        if field == "profile":
            assert result["support"]["资料日期"] == "2026-05-01"
            assert "竹园" in result["support"]["校区与住宿"]
        assert ("phone" in result) == (field != "email")
        assert client.post(path, headers=headers, json={**query, "student_id": "202210700003"}).status_code == 403
