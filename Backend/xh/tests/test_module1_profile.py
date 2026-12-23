from dataclasses import replace
import json
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from app.agents.profile import RuleBasedProfileAgent
from app.authorization import MockIdentityAuthorization
from app.data.excel_source import ExcelAcademicDataSource
from app.data.fallback_source import FallbackAcademicDataSource
from app.data.mock_source import MockAcademicDataSource
from app.domain.academic.profile_service import AcademicProfileService
from app.errors import AppError
from app.storage.profile_store import JsonAcademicProfileStore

DATA = Path(__file__).parents[1] / "app" / "data" / "mock" / "academic.json"
REPO_ROOT = Path(__file__).parents[3]


def _xlsx(path: Path, headers: list[str], rows: list[list]) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    workbook.save(path)


def _excel_files(directory: Path) -> None:
    _xlsx(directory / "students.xlsx", ["学号", "姓名", "专业", "年级", "所在班级"], [["S001", "张三", "计科", "2024", "1班"]])
    _xlsx(directory / "academic_summary.xlsx", ["学号"], [["S001"]])
    _xlsx(directory / "course_results.xlsx", ["学号", "学期", "课程号", "课程名称", "课程性质", "学分", "成绩"], [["S001", "2026-2", "C1", "高数", "core", 4, 80], ["S001", "2026-1", "C0", "程序设计", "core", 3, 70]])
    _xlsx(directory / "attendance.xlsx", ["学号", "学期", "课程号", "缺勤次数"], [["S001", "2026-2", "C1", 1], ["S001", "2026-1", "C0", 2]])
    _xlsx(directory / "credit_progress.xlsx", ["学号", "学期", "已获得总学分", "应获学分"], [["S001", "2026-2", 30, 32], ["S001", "2026-1", 20, 24]])


def test_excel_source_is_all_or_nothing(tmp_path):
    mock = MockAcademicDataSource(DATA)
    source = FallbackAcademicDataSource(ExcelAcademicDataSource(tmp_path), mock, mock)
    assert source.source_kind == "mock"
    _excel_files(tmp_path)
    source = FallbackAcademicDataSource(ExcelAcademicDataSource(tmp_path), mock, mock)
    assert source.source_kind == "excel"
    facts = source.get_latest_facts("S001")
    assert facts.term == "2026-2"
    assert len(facts.history) == 2


def test_excel_mixed_term_formats_and_historical_comparison(tmp_path):
    _excel_files(tmp_path)
    _xlsx(
        tmp_path / "course_results.xlsx",
        ["学号", "学期", "课程号", "课程名称", "成绩"],
        [
            ["S001", "2025-autumn", "C0", "历史课程", 90],
            ["S001", "2026-spring", "C1", "春季课程", 80],
            ["S001", "2026-2", "C2", "秋季课程", 70],
            ["S001", "2026", "C3", "学期未知", 99],
        ],
    )
    source = ExcelAcademicDataSource(tmp_path)
    autumn = source.get_facts("S001", "2026-autumn")
    spring = source.get_facts("S001", "2026-1")
    assert source.get_latest_facts("S001").term == "2026-2"
    assert [period.term for period in autumn.history] == ["2026-2", "2026-1", "2025-2"]
    assert autumn.attendance[0]["absence_count"] == 1
    assert RuleBasedProfileAgent().build_profile(autumn).indicators.average_score_change == -10
    assert RuleBasedProfileAgent().build_profile(spring).indicators.average_score_change == -10
    assert source.get_facts("S001", "2026").previous_courses is None


def test_remedial_explicit_zero_is_distinct_from_missing(tmp_path):
    _excel_files(tmp_path)
    _xlsx(
        tmp_path / "remedial_records.xlsx",
        ["学号", "学期", "课程号", "类型", "次数"],
        [["S001", "2026-autumn", None, "no_records", 0]],
    )
    source = ExcelAcademicDataSource(tmp_path)
    agent = RuleBasedProfileAgent()
    confirmed = agent.build_profile(source.get_facts("S001", "2026-2")).indicators
    missing = agent.build_profile(source.get_facts("S001", "2026-1")).indicators
    assert (confirmed.remedial_course_count, confirmed.retake_course_count) == (0, 0)
    assert (missing.remedial_course_count, missing.retake_course_count) == (None, None)


def test_header_only_attendance_is_missing_not_zero(tmp_path):
    _excel_files(tmp_path)
    _xlsx(tmp_path / "attendance.xlsx", ["学号", "学期", "课程号", "缺勤次数"], [])
    source = ExcelAcademicDataSource(tmp_path)
    assert source.is_available() is True
    facts = source.get_latest_facts("S001")
    profile = RuleBasedProfileAgent().build_profile(facts)
    assert facts.attendance is None
    assert "attendance" in facts.missing_fields
    assert profile.indicators.absence_count is None


def test_time_decay_uses_prior_terms_as_baseline(tmp_path):
    _excel_files(tmp_path)
    facts = ExcelAcademicDataSource(tmp_path).get_latest_facts("S001")
    profile = RuleBasedProfileAgent(decay_factor=0.6).build_profile(facts)
    trend = next(item for item in profile.trends if item.metric == "average_score")
    assert trend.current_value == 80
    assert trend.historical_baseline == 70
    assert trend.change == 10
    assert trend.direction == "up"
    assert profile.student.name == "张*"


def test_profile_store_reuses_archives_and_protects_real_data(tmp_path):
    facts = MockAcademicDataSource(DATA).get_latest_facts("S001")
    agent = RuleBasedProfileAgent()
    store = JsonAcademicProfileStore(tmp_path)
    real = agent.build_profile(replace(facts, source_kind="excel", source_trust=1))
    assert store.save(real).source_kind == "excel"
    assert store.save(real).source_fingerprint == real.source_fingerprint
    mock_changed = agent.build_profile(replace(facts, term="changed", source_kind="mock", source_trust=0))
    assert store.save(mock_changed).source_kind == "excel"
    changed_real = real.model_copy(update={"source_fingerprint": "new-fingerprint"})
    assert store.save(changed_real).source_fingerprint == "new-fingerprint"
    assert len(store.history("S001")) == 1


def test_profile_service_accepts_student_id_or_unique_name(tmp_path):
    mock = MockAcademicDataSource(DATA)
    service = AcademicProfileService(mock, RuleBasedProfileAgent(), JsonAcademicProfileStore(tmp_path))
    by_id = service.get_or_refresh("T001", "S001")
    by_name = service.get_or_refresh("T001", "脱敏学生A")
    assert by_id.student.student_id == "S001"
    assert by_name.source_fingerprint == by_id.source_fingerprint


def test_duplicate_name_returns_authorized_class_and_student_id(tmp_path):
    payload = json.loads(DATA.read_text(encoding="utf-8"))
    payload["students"] = [
        {"student_id": "S101", "name": "王同学", "major": "计科", "grade": "2024", "class_name": "计科2401"},
        {"student_id": "S102", "name": "王同学", "major": "计科", "grade": "2024", "class_name": "计科2402"},
        {"student_id": "S103", "name": "王同学", "major": "计科", "grade": "2024", "class_name": "计科2403"},
    ]
    payload["counselor_scopes"] = [
        {"counselor_id": "T001", "student_id": "S101", "active": True},
        {"counselor_id": "T001", "student_id": "S102", "active": True},
    ]
    payload["terms"] = []
    data_file = tmp_path / "duplicate_names.json"
    data_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    service = AcademicProfileService(
        MockAcademicDataSource(data_file),
        RuleBasedProfileAgent(),
        JsonAcademicProfileStore(tmp_path / "profiles"),
    )

    with pytest.raises(AppError) as caught:
        service.get_or_refresh("T001", "王同学")

    assert caught.value.status_code == 409
    assert caught.value.code == "STUDENT_NAME_AMBIGUOUS"
    assert caught.value.details["candidates"] == [
        {"student_id": "S101", "class_name": "计科2401"},
        {"student_id": "S102", "class_name": "计科2402"},
    ]


def test_mock_identity_supports_all_prefix_and_exact_scopes(tmp_path):
    identity = {
        "users": {
            "all": {"role": "counselor", "student_scope": ["*"]},
            "empty": {"role": "counselor", "student_scope": [""]},
            "malformed": {"role": "counselor", "student_scope": "*"},
            "prefix": {"role": "counselor", "student_scope": ["2022107000"]},
            "exact": {"role": "counselor", "student_scope": ["202210700001"]},
            "student": {"role": "student", "student_scope": ["*"]},
        }
    }
    path = tmp_path / "identity.json"
    path.write_text(json.dumps(identity), encoding="utf-8")
    policy = MockIdentityAuthorization(path)
    assert policy.is_authorized("all", "any-student") is True
    assert not policy.is_authorized("empty", "202210700001")
    assert not policy.is_authorized("malformed", "202210700001")
    assert not policy.is_authorized("exact", "202210700001-extra")
    assert policy.is_authorized("prefix", "202210700020") is True
    assert policy.is_authorized("prefix", "S001") is False
    assert policy.is_authorized("exact", "202210700001") is True
    assert policy.is_authorized("exact", "202210700002") is False
    assert policy.is_authorized("student", "202210700001") is False


def test_repository_course_ids_are_consistent_across_students_terms_and_files():
    def rows(name):
        workbook = load_workbook(REPO_ROOT / "data" / "academic" / name, read_only=True, data_only=True)
        try:
            return list(workbook.active.iter_rows(min_row=2, values_only=True))
        finally:
            workbook.close()

    courses = {}
    results = set()
    for student, term, code, name, *_ in rows("course_results.xlsx"):
        assert code and name
        assert courses.setdefault(code, name) == name
        key = (student, term, code)
        assert key not in results
        results.add(key)
    assert len(courses) == len(set(courses.values())) > 0

    for student, term, code, *_ in rows("attendance.xlsx"):
        assert (student, term, code) in results
    for student, term, code, name, kind, *_ in rows("remedial_records.xlsx"):
        if kind != "no_records":
            assert (student, term, code) in results
            assert courses[code] == name


def test_repository_mock_dataset_builds_excel_profile_with_provenance(tmp_path):
    excel = ExcelAcademicDataSource(REPO_ROOT / "data" / "academic")
    fallback = MockAcademicDataSource(DATA)
    authorization = MockIdentityAuthorization(REPO_ROOT / "data" / "mock" / "identity.json")
    source = FallbackAcademicDataSource(excel, fallback, authorization)
    service = AcademicProfileService(
        source,
        RuleBasedProfileAgent(),
        JsonAcademicProfileStore(tmp_path),
    )
    assert excel.is_available() is True
    assert authorization.is_authorized("teacher_001", "202210700001") is True
    assert authorization.is_authorized("teacher_002", "202210700020") is True
    profile = service.get_or_refresh("teacher_001", "202210700001")
    assert profile.source_kind == "excel"
    assert profile.term == "2026-2"
    assert profile.indicators.gpa is not None
    assert profile.indicators.rank is not None
    assert profile.indicators.cet4_score is not None
    assert profile.indicators.absence_count == 0
    assert profile.indicators.average_score_change == pytest.approx(-9, abs=0.02)
    assert profile.indicators.remedial_course_count == 1
    assert profile.data_as_of.startswith("2026-11-16")
    assert any(source_name.startswith("manifest:就业.xlsx:version=1") for source_name in profile.sources)
