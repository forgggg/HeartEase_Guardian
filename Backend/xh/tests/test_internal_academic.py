import json

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.data.mock_source import MockAcademicDataSource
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
    assert len(before["courses"]) == len(data["terms"][0]["courses"])
    assert before["courses"][0].keys() == {"course_name", "credits", "score", "passed"}

    data["terms"][0]["courses"][0]["score"] = 99
    config.data_file.write_text(json.dumps(data))
    after = client.post(f"{PREFIX}/overview", headers=AUTH, json=request).json()
    assert after["average_score"] > before["average_score"]
    assert after["courses"][0]["score"] == 99

    previous = client.post(f"{PREFIX}/overview", headers=AUTH, json={**request, "period": "previous"}).json()
    assert previous["requested_term"] == "2026-spring"
    assert not previous["period_matches"]
    assert previous["term"] == "2026-autumn"
    assert not config.var_dir.exists()


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("spring,autumn", [("spring", "autumn"), ("1", "2")])
def test_latest_overview_and_history_use_academic_term_order(internal, reverse, spring, autumn):
    client, config, data = internal
    template = data["terms"][0]
    terms = [f"2026-{autumn}", f"2026-{spring}", f"2025-{autumn}"]
    records = [
        dict(template, term=term, courses=[dict(template["courses"][0], score=score, passed=True)])
        for term, score in zip(terms, [91, 79, 68], strict=True)
    ]
    data["terms"] = [*records, dict(template, student_id="S002", term="2027-autumn")]
    if reverse:
        data["terms"].reverse()
    config.data_file.write_text(json.dumps(data))
    source = MockAcademicDataSource(config.data_file)
    assert [entry.term for entry in source.get_facts("S001", terms[1]).history] == terms
    assert source.get_latest_facts("S002").term == "2027-autumn"
    assert source.get_latest_facts("no-such-student") is None
    request = {**ACTOR, "student_id": "S001"}
    for period, expected, score in [("latest", terms[0], 91), ("current", terms[0], 91), ("previous", terms[1], 79)]:
        response = client.post(f"{PREFIX}/overview", headers=AUTH, json={**request, "period": period})
        assert response.status_code == 200
        result = response.json()
        assert result["period_matches"] and result["term"] == expected
        assert result["average_score"] == score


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


def test_fenghuo_reads_only_and_scopes_each_purpose(internal):
    client, config, data = internal
    url = f"{PREFIX}/fenghuo"
    body = {**ACTOR, "student_id": "S001"}
    for purpose in ("history", "risk", "program", "combined"):
        query = {**body, "purpose": purpose}
        assert client.post(url, json=query).status_code == 401
        assert client.post(url, headers=AUTH, json={**query, "student_id": "S003"}).status_code == 404
        assert client.post(url, headers=AUTH, json={**query, "counselor_id": "T002"}).status_code == 404
        response = client.post(url, headers=AUTH, json=query)
        assert response.status_code == 200
        result = response.json()
        assert result["purpose"] == purpose
        if purpose == "history":
            assert result["records"] == []
            assert "terms" not in result
        elif purpose in {"risk", "combined"}:
            assert ("grade" in result and "major" in result) == (purpose == "combined")
            assert result["signal"]["version"] == "integration-demo-v1"
            assert "records" not in result
        else:
            assert set(result) == {"student_id", "purpose", "class_name", "grade", "major", "source_kind"}
    previous = client.post(url, headers=AUTH, json={**body, "purpose": "risk", "period": "previous"}).json()
    assert "signal" not in previous and previous["term"] == "2026-spring"
    assert {p.name for p in config.var_dir.iterdir()} == {"audit"}  # No business writes.
    config.app_env = "prod"
    assert client.post(url, headers=AUTH, json=query).status_code == 404


def test_fenghuo_history_preserves_original_decision_and_hides_notes(internal):
    from app.integrations.fenghuo import LocalFenghuoAdapter
    from app.schemas.fenghuo import ReviewInput
    from app.storage.fenghuo_audit import Event
    from app.schemas.integrations import FenghuoRequest
    from app.storage.warning_store import WarningStore

    client, config, _ = internal
    adapter = LocalFenghuoAdapter(config)
    store = WarningStore(config.var_dir)
    for sid, term, count in (("S002", "2026-2", 9), ("S001", "2026-spring", 7),
                             ("S001", "2026-2", 0), ("S001", "2026-2", 2)):
        saved = adapter.detect(FenghuoRequest(
            student_id=sid, request_id=f"{sid}-{term}-{count}", term=term,
            facts={"failed_course_count": count, "absence_count": 0},
        ))
    store.review(saved.record_id, ReviewInput(outcome="rejected", note="private-note"),
                 Event(config.var_dir, "review_warning", "T001", "counselor", can_review=True), lambda sid: sid == "S001")
    query = {**ACTOR, "student_id": "S001", "purpose": "history"}
    url = f"{PREFIX}/fenghuo"
    response = client.post(url, headers=AUTH, json=query)
    assert response.status_code == 200
    assert all(x not in response.text for x in ("private-note", "T001", saved.record_id, "S002", "source_locator"))
    records = response.json()["records"]
    assert len(records) == 1 and records[0]["review"] == "rejected"
    assert records[0]["signal"]["conditions"][0]["actual_value"] == 2
    assert records[0]["signal"]["version"] == "integration-demo-v1"
    previous = client.post(url, headers=AUTH, json={**query, "period": "previous"}).json()
    assert previous["records"][0]["signal"]["conditions"][0]["actual_value"] == 7
    store.path.write_bytes(b"broken")
    assert client.post(url, headers=AUTH, json=query).status_code == 503


def test_fenghuo_rule_term_aliases_are_consistent():
    from app.domain.fenghuo import RuleSet, evaluate_rules

    rules = RuleSet.model_validate_json(Settings(_env_file=None).fenghuo_rules_file.read_text())
    for rule in rules.rules:
        rule.terms = ["2026-autumn"]
    facts = {"failed_course_count": 0, "absence_count": 5}
    assert evaluate_rules(rules, facts=facts, term="2026-2").status == "hit"
    assert evaluate_rules(rules, facts=facts, term="2026-1").rule_decisions == []


def test_fenghuo_combined_does_not_mix_future_or_non_adjacent_terms(internal):
    client, config, data = internal
    body = {**ACTOR, "student_id": "S001", "purpose": "combined"}
    url = f"{PREFIX}/fenghuo"
    current = data["terms"][0]
    for term in ("2025-autumn", "2026-spring", "2027-spring"):
        data["terms"].append({**current, "term": term})
    config.data_file.write_text(json.dumps(data))
    result = client.post(url, headers=AUTH, json=body).json()
    terms = result["terms"]
    assert [t["term"] for t in terms] == ["2026-autumn", "2026-spring", "2025-autumn"]
    assert terms[0] == dict(term="2026-autumn", average=62.4, failed=3, unknown=0, required_failed=["大学物理"])
    assert not terms[1]["required_failed"]
    prior = client.post(url, headers=AUTH, json={**body, "purpose": "risk", "period": "previous"}).json()
    assert [t["term"] for t in prior["terms"]] == ["2026-spring", "2025-autumn"]
    data["terms"] = [row for row in data["terms"] if row["term"] != "2026-spring"]
    config.data_file.write_text(json.dumps(data))
    assert client.post(url, headers=AUTH, json=body).json()["terms"] == terms[:1]
    assert {p.name for p in config.var_dir.iterdir()} == {"audit"}  # No business writes.


@pytest.mark.parametrize("duplicate", ["attempt", "unnumbered", "term"])
def test_fenghuo_unresolved_attempts_do_not_double_count(internal, duplicate):
    client, config, data = internal
    courses = data["terms"][0]["courses"]
    if duplicate == "term":
        data["terms"].append(data["terms"][0])
    else:
        if duplicate == "unnumbered":
            courses[0]["course_id"] = "None"
        courses.append(courses[0])
    config.data_file.write_text(json.dumps(data))
    body = {**ACTOR, "student_id": "S001", "purpose": "risk"}
    result = client.post(f"{PREFIX}/fenghuo", headers=AUTH, json=body).json()
    assert result["terms"] == []
    conditions = {c["field"]: c for c in result["signal"]["conditions"]}
    assert conditions["failed_course_count"]["status"] == "insufficient_data"
    assert conditions["absence_count"]["actual_value"] == 8


def test_roster_projection_uses_active_authorization_only(internal):
    client, config, data = internal
    url = f"{PREFIX}/fenghuo/screen"
    body = {**ACTOR, "purpose": "combined"}
    assert client.post(url, json=body).status_code == 401
    for selected, expected in [([], []), (["S003"], []), (["S002", "S003"], ["S002"])]:
        scoped = client.post(url, headers=AUTH, json={**body, "student_ids": selected})
        assert [row["student_id"] for row in scoped.json()["rows"]] == expected
    assert client.post(url, headers=AUTH, json={**body, "counselor_id": "T002"}).json()["rows"] == []
    for purpose in ("combined", "program", "risk"):
        response = client.post(url, headers=AUTH, json={**body, "purpose": purpose})
        assert response.status_code == 200
        rows = response.json()["rows"]
        assert [r["student_id"] for r in rows] == ["S001", "S002"]
        assert all(r["data"]["purpose"] == purpose for r in rows)
        assert all(s not in response.text for s in ("S003", "counselor_id", "course_id", "student_scope", "phone"))
        assert ("terms" in rows[0]["data"]) == (purpose != "program")
        assert ("major" in rows[0]["data"]) == (purpose != "risk")
        if purpose != "program":
            assert rows[0]["data"]["signal"]["level"] == "high"
    data["counselor_scopes"][0]["active"] = False
    config.data_file.write_text(json.dumps(data))
    assert [r["student_id"] for r in client.post(url, headers=AUTH, json=body).json()["rows"]] == ["S002"]
    assert {p.name for p in config.var_dir.iterdir()} == {"audit"}  # No business writes.
    config.app_env = "prod"
    assert client.post(url, headers=AUTH, json=body).status_code == 404


def test_screen_cannot_switch_rosters_or_silently_truncate(internal, tmp_path):
    client, config, data = internal
    url = f"{PREFIX}/fenghuo/screen"
    body = {**ACTOR, "purpose": "risk"}
    config.academic_data_mode = "auto"
    config.academic_excel_dir = tmp_path / "missing"
    assert client.post(url, headers=AUTH, json=body).status_code == 503
    config.academic_data_mode = "mock"
    data["students"].append(data["students"][0])
    config.data_file.write_text(json.dumps(data))
    assert client.post(url, headers=AUTH, json=body).status_code == 503


def test_screen_one_hundred_authorized_students_and_a_missing_row(internal):
    client, config, data = internal
    for i in range(98):
        sid = f"demo-{i}"
        data["students"].append({**data["students"][0], "student_id": sid})
        data["counselor_scopes"].append({"counselor_id": "T001", "student_id": sid, "active": True})
        if i:
            data["terms"].append({**data["terms"][0], "student_id": sid})
    config.data_file.write_text(json.dumps(data))
    result = client.post(f"{PREFIX}/fenghuo/screen", headers=AUTH, json={**ACTOR, "purpose": "combined"})
    assert result.status_code == 200
    rows = {r["student_id"]: r["data"] for r in result.json()["rows"]}
    assert len(rows) == 100 and "S003" not in rows
    assert "signal" not in rows["demo-0"] and rows["demo-97"]["signal"]["level"] == "high"
    assert {p.name for p in config.var_dir.iterdir()} == {"audit"}  # No business writes.
