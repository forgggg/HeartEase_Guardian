import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select

from app.config import REPO_DIR, settings
from app.main import app
from app.models import StudentMatchProfile
from app.recruitment.query import fetch_matches
from app.recruitment.seed import import_mock_records, read_mock_records
from app.recruitment.tables import company, job, metadata

client = TestClient(app)
root = REPO_DIR / "data" / "mock"
scenarios = {
    item["id"]: item for item in json.loads((root / "scenarios.json").read_text())["cases"]
}


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setenv("DATA_MODE", "mock")
    monkeypatch.setenv("RECRUITMENT_BACKEND", "mock")
    monkeypatch.delenv("RECRUITMENT_AS_OF", raising=False)
    settings.cache_clear()
    try:
        yield
    finally:
        settings.cache_clear()


def _call(case_id, **overrides):
    scenario = scenarios[case_id]["input"]
    params = {"student_id": scenario["student_id"], **overrides}
    if "role_ids" in scenario:
        params["role_ids"] = scenario["role_ids"]
    return client.get("/recruitment/matches", params=params,
                      headers={"X-User-Id": scenario["actor_id"]})


def _by_job(page):
    return {item["job"]["job_id"]: item for item in page["items"]}


@pytest.mark.parametrize("case_id", ["S01", "S02", "S03", "S04", "S05", "S06", "S07", "S14"])
def test_recruitment_acceptance_scenarios(demo, case_id):
    response = _call(case_id, limit=100)
    assert response.status_code == 200
    result = response.json()
    assert result["as_of"] == "2026-05-01" and result["data_source"] == "mock"
    matching = _by_job(result)
    expected = scenarios[case_id]["expected"]
    if "eligible_job_ids" in expected:
        assert list(matching) == expected["eligible_job_ids"]
        assert result["job_count"] == expected["job_count"]
        assert result["company_count"] == expected["company_count"]
    assert set(expected.get("eligible_job_ids_contains", [])) <= matching.keys()
    if reasons := expected.get("excluded_reasons_contains"):
        excluded = _by_job(_call(case_id, status="ineligible", limit=100).json())
        for key, codes in reasons.items():
            assert set(codes) <= set(excluded[key]["excluded_reasons"])
    if pending := expected.get("pending_jobs"):
        results = _by_job(_call(case_id, status="needs_confirmation", limit=100).json())
        assert {key: item["missing_fields"] for key, item in results.items()} == pending
    if case_id == "S03":
        assert matching["job_022"]["job"]["closes_on"] == result["as_of"]
    if case_id == "S14":
        assert matching["job_024"]["job"]["published_on"] == result["as_of"]


def test_sql_counts_are_independent_of_pagination(demo):
    first = _call("S01", limit=1).json()
    second = _call("S01", limit=1, offset=1).json()
    empty = _call("S01", limit=1, offset=2).json()
    assert [list(_by_job(page)) for page in (first, second, empty)] == [["job_001"], ["job_002"], []]
    assert {(page["company_count"], page["job_count"], page["total"])
            for page in (first, second, empty)} == {(1, 2, 2)}
    assert first["items"][0]["job"]["source"]["record_id"] == "job_001"
    assert first["items"][0]["job"]["requirements"]["minimum_gpa"] == 3.2
    assert "gpa" in first["items"][0]["matched_conditions"]


@pytest.mark.parametrize("case_id", ["S08", "S09"])
def test_recruitment_requires_student_access(demo, case_id):
    response = _call(case_id)
    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN_STUDENT"


def test_reimport_keeps_counts_and_replaces_rules():
    companies, jobs = read_mock_records(root)
    db = create_engine("sqlite://")
    with db.begin() as conn:
        metadata.create_all(conn)
        import_mock_records(conn, companies, jobs)
        # Same ID removes its obsolete certificate restriction on import.
        modified_jobs = [
            item.model_copy(update={
                "requirements": item.requirements.model_copy(update={"required_certificate_ids": []}),
            }) if item.job_id == "job_003" else item
            for item in jobs
        ]
        import_mock_records(conn, companies, modified_jobs)
        assert conn.scalar(select(func.count()).select_from(company)) == 12
        assert conn.scalar(select(func.count()).select_from(job)) == 36
        profile = StudentMatchProfile(
            student_id="example", major_id="080901", degree_id="bachelor",
            graduation_year=2026, gpa=3.57, skill_ids=["java", "mysql"], certificate_ids=[],
        )
        _, matches = fetch_matches(conn, profile, date(2026, 5, 1), ["backend_java"], "eligible", 100, 0)
        assert "job_003" in {match.job.job_id for match in matches}
    db.dispose()
