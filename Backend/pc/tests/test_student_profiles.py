from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.data import source
from app.errors import AppError
from app.identity import CurrentUser
from app.main import app
from app.student_profiles import get_matching_profile

client = TestClient(app)
teacher = CurrentUser(id="teacher_001", name="辅导员", role="counselor", scope=["*"])


def test_matching_and_resume_use_the_same_fixed_experience():
    sid = "202210700001"
    match = get_matching_profile(sid, teacher).model_dump()
    profile = client.get(f"/students/{sid}").json()
    response = client.post("/resume/write", json={"student_id": sid, "template_id": "tech"})
    assert response.status_code == 200
    resume = response.json()["doc"]

    assert match["major_id"] == "080901"
    assert match["degree_id"] == "bachelor"
    assert match["graduation_year"] == 2026
    assert match["profile_as_of"] == date(2026, 5, 1)
    assert match["skill_ids"] == profile["skill_ids"] == ["java", "spring_boot", "mysql", "git"]
    assert match["preferences"]["city_ids"] == ["610100"]
    assert not {"name", "phone", "email", "gender"} & match.keys()
    assert resume["skills"] == profile["skills"] == ["Java", "Spring Boot", "MySQL", "Git"]
    assert resume["certificates"] == ["CET-4 528"]
    for field, tags_field in (("projects", "project_tags"), ("internships", "internship_tags")):
        assert len(profile[field]) == len(resume[field]) == 1
        item = profile[field][0]
        assert match[tags_field] == sorted(item["tags"])
        assert resume[field][0] == {
            key: item[key] for key in ("title", "org", "start", "end", "bullets")
        }
    assert resume["projects"][0]["title"] == "校园设备借用服务"


def test_matching_keeps_unknown_certificates_and_known_empty_experience():
    sid = "202210700008"
    match = get_matching_profile(sid, teacher)
    assert match.certificate_ids is None
    assert match.internship_tags == []
    profile = client.get(f"/students/{sid}").json()
    assert profile["certificate_ids"] is None
    assert profile["cet4"] is None and profile["cet6"] is None
    response = client.post("/resume/write", json={"student_id": sid})
    assert response.status_code == 200
    assert response.json()["doc"]["certificates"] == []


def test_new_excel_student_has_no_invented_experience(monkeypatch):
    sid = "202210799999"
    monkeypatch.setattr(source, "mode", lambda: "auto")
    monkeypatch.setattr(source, "_xlsx_rows", lambda: {sid: {"id": sid, "name": "新同学"}})
    match = get_matching_profile(sid, teacher)
    assert match.gpa is None
    assert match.skill_ids is None
    assert match.project_tags is None
    assert match.preferences is None


def test_matching_and_resume_stream_enforce_student_access():
    sid = "202210700002"
    student = CurrentUser(
        id="student_001", name="学生", role="student", scope=["202210700001"]
    )
    with pytest.raises(AppError, match="无权查看") as exc:
        get_matching_profile(sid, student)
    assert exc.value.status == 403
    response = client.post(
        "/resume/write/stream", json={"student_id": sid}, headers={"X-User-Id": student.id}
    )
    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN_STUDENT"
