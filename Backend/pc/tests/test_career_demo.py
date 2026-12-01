import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app

client = TestClient(app)


@pytest.fixture
def demo(monkeypatch):
    for key, value in {
        "APP_ENV": "dev", "DATA_MODE": "mock", "RECRUITMENT_BACKEND": "mock",
        "RECRUITMENT_AS_OF": "2026-05-01", "IDENTITY_MODE": "mock",
    }.items():
        monkeypatch.setenv(key, value)
    settings.cache_clear()
    try:
        yield
    finally:
        settings.cache_clear()


def _consult(question, user_id="teacher_001"):
    return client.post("/career/consult", json={"question": question}, headers={"X-User-Id": user_id})


def test_consult_links_alumni_evidence_and_ranks_eligible_jobs(demo):
    question = "张晨想在西安做 Java 后端，有什么建议？"
    response = _consult(question)
    assert response.status_code == 200
    result = response.json()
    assert (result["student_id"], result["city_ids"]) == ("202210700001", ["610100"])
    assert (result["company_count"], result["job_count"]) == (1, 2)
    assert [item["match"]["job"]["job_id"] for item in result["jobs"]] == ["job_002", "job_001"]
    first, second = result["jobs"]
    assert first["score"] > second["score"]
    assert second["skill_gaps"] == ["redis"]
    evidence = {item["case_id"] for item in result["directions"][0]["cases"]}
    assert set(first["evidence_case_ids"]) == evidence
    assert all(item["graduation_year"] < 2026 for item in result["directions"][0]["cases"])
    assert result == _consult(question).json()


def test_pending_and_history_only_do_not_enter_current_jobs(demo):
    qa = _consult("学号202210700008有哪些软件测试方向的岗位？").json()
    assert qa["pending_job_count"] == 1
    assert qa["pending_jobs"][0]["job"]["job_id"] == "job_008"
    assert all(item["match"]["job"]["job_id"] != "job_008" for item in qa["jobs"])

    history = _consult("学号202210700020有哪些安全工程方向可参考？").json()
    assert history["jobs"] == []
    assert history["directions"][0]["role_id"] == "security_engineering"
    assert history["directions"][0]["eligible_job_count"] == 0
    assert history["directions"][0]["cases"]


def test_consult_enforces_permissions(demo):
    response = _consult("学生202210700002有哪些岗位推荐？", "student_001")
    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN_STUDENT"
