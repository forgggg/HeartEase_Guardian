import json
import shutil
from datetime import date

import pytest

from Backend.fenghuo.program import MOCK, Program, Progress, load_program, program_answer
from Backend.fenghuo.signals import Snapshot, history_answer, risk_answer
from Backend.wendian.plans import find_plan


def student(**values):
    args = dict(student_id="202210700001", source_kind="excel", purpose="program",
                grade="2022", major="计算机科学与技术", class_name="计算机科学与技术2201班")
    return Snapshot(**{**args, **values})


def test_cumulative_gap_not_semester_and_no_graduation_guarantee():
    program = load_program(student(), need_progress=True)
    text, complete = program_answer(program)
    assert complete and "154 学分" in text and "还差 6 学分" in text
    assert "2026-05-01" in text and "128 学分" in text and "答辩" in text
    assert "若毕业审核前" in text and "成绩认定" in text
    text, _ = program_answer(Program(program.plan, Progress(166, date(2026, 5, 1))))
    assert "已达到总学分门槛" in text and "不足以确定" in text and "还差" not in text
    policy = load_program(student(), need_progress=False)
    assert policy.plan == program.plan and policy.progress is None
    assert "154" not in program_answer(policy, policy_only=True)[0]


@pytest.mark.parametrize("overrides", [
    {"grade": "2023"}, {"class_name": "别班"}, {"major": "其他专业"},
    {"source_kind": "mysql"}, {"student_id": "mock-wendian-student-2023-01"},
])
def test_mismatched_profile_never_inherits_mock_progress(overrides):
    program = load_program(student(**overrides), need_progress=True)
    assert program == Program()
    text, complete = program_answer(program)
    assert not complete and "154" not in text and "160" not in text


def test_missing_progress_shows_verified_plan_only():
    case = load_program(student(student_id="202210700002"), need_progress=True)
    text, complete = program_answer(case)
    assert not complete and "160" in text and "154" not in text and "无法计算" in text


@pytest.mark.parametrize("mode", ["earned", "scope", "date", "plan"])
def test_snapshot_drift_blocks_gap(tmp_path, mode):
    shutil.copytree(MOCK / "wendian", tmp_path / "wendian")
    profiles = json.loads((MOCK / "counselor_profiles.json").read_text())
    item = profiles[student().student_id]
    if mode == "earned":
        item["progress"]["earned"] = 155
    elif mode == "scope":
        path = tmp_path / "wendian/student_contexts.json"
        path.write_text(path.read_text().replace("program_cumulative", "semester"))
    elif mode == "date":
        item["as_of"] = "2026-06-01"
    else:
        item["progress"]["plan"] = "old"
    (tmp_path / "counselor_profiles.json").write_text(json.dumps(profiles))
    case = load_program(student(), root=tmp_path, need_progress=True)
    text, complete = program_answer(case)
    assert not complete and "还差" not in text and "154" not in text


@pytest.mark.parametrize("mode", ["expired", "private", "ambiguous", "wrong_source", "not_effective", "altered"])
def test_only_unique_active_plan_with_matching_source_is_usable(tmp_path, mode):
    shutil.copytree(MOCK / "wendian", tmp_path / "wendian")
    path = tmp_path / "wendian/documents.json"
    catalog = json.loads(path.read_text())
    doc = next(d for d in catalog["documents"] if d["version_id"] == "mock-cs-plan-2022-v1")
    if mode == "expired":
        doc["expires_on"] = "2023-01-01"
    elif mode == "private":
        doc["visibility"] = "private"
    elif mode == "ambiguous":
        catalog["documents"].append(doc)
    elif mode == "not_effective":
        doc["effective_on"] = "2030-01-01"
    elif mode == "wrong_source":
        doc["clauses"][1]["source_ref"] = "mock://wendian/other/credits"
    else:
        doc["clauses"][1]["quote"] = doc["clauses"][1]["quote"].replace("160", "100")
    path.write_text(json.dumps(catalog))
    assert find_plan("080901", 2022, "undergraduate", path=path, today=date(2026, 5, 1)) is None
    assert find_plan("080901", 2023, "undergraduate", path=path).minimum == 164


def test_hit_and_incomplete_signals_are_both_preserved():
    data = student(purpose="risk", term="2026-2", signal={
        "version": "integration-demo-v1", "level": "high", "conditions": [
            dict(field="absence_count", operator=">=", threshold=5, actual_value=5, status="hit"),
            dict(field="failed_course_count", operator=">=", threshold=2, actual_value=None, status="insufficient_data"),
        ],
    })
    text, complete = risk_answer(data)
    assert not complete and "高风险" in text and "缺勤次数 5" in text and "未通过课程数待核实" in text
    assert "未新增" in text
    no_rules = student(purpose="risk", term="2026-2", signal=dict(version="v2", level="none", conditions=[]))
    assert "暂无适用规则" in risk_answer(no_rules)[0]


@pytest.mark.parametrize("review,expected", [(None, "待复核"), ("confirmed", "复核确认"), ("rejected", "复核驳回")])
def test_review_and_snapshot_version(review, expected):
    data = student(purpose="history", term="2026-2", records=[{
        "created_at": "2026-11-16T01:30:00Z", "review": review,
        "signal": {"version": "historical-v1", "level": "high", "conditions": [
            dict(field="absence_count", operator=">=", threshold=5, actual_value=7, status="hit"),
        ]},
    }])
    text, complete = history_answer(data)
    assert complete and expected in text and "historical-v1" in text and "缺勤次数 7" in text
    assert "2026-11-16 09:30" in text


@pytest.mark.parametrize("mode", ["private", "expired", "future", "conflict", "rewrite", "other_version", "missing"])
def test_advisory_rules_require_verified_policy(tmp_path, mode):
    from Backend.xh.app.domain.fenghuo_policy import risk_policy
    from Backend.fenghuo.program import assess_program
    from Backend.fenghuo.signals import assess_term

    shutil.copytree(MOCK / "wendian", tmp_path / "wendian")
    path = tmp_path / "wendian/documents.json"
    catalog = json.loads(path.read_text())
    doc = next(d for d in catalog["documents"] if d["topic"] == "academic_risk")
    assert len(risk_policy(path)) == 10
    if mode == "private":
        doc["owner_id"] = "teacher_001"
    elif mode == "expired":
        doc["expires_on"] = "2024-01-01"
    elif mode == "future":
        doc["published_on"] = "2099-01-01"
    elif mode == "conflict":
        catalog["documents"].append(doc)
    elif mode == "rewrite":
        source = path.parent / doc["source_path"]
        source.write_text(source.read_text().replace("10 分", "4 分"))
        doc["clauses"][5]["quote"] = doc["clauses"][5]["quote"].replace("10 分", "4 分")
    elif mode == "other_version":
        doc["version_id"] = "alternate"
    else:
        (path.parent / doc["source_path"]).unlink()
    path.write_text(json.dumps(catalog))
    policy = risk_policy(path)
    assert not policy
    record = student(purpose="risk", term="2026-2", terms=[dict(term="2026-2", failed=3, unknown=0, average=60)])
    assert assess_term(record, policy=policy).level == "unknown"
    result = assess_program(load_program(student(), need_progress=True), policy=policy)
    assert not result.complete and "暂不评定" in result.text and "高风险" not in result.text


def test_additional_major_and_cohort_match_without_borrowing_credits():
    cs = student(student_id="S001", grade="2024", class_name="计科2401", source_kind="mock")
    result = load_program(cs, need_progress=True)
    assert result.plan.minimum == 162 and result.progress is None
    se = student(student_id="mock-se-2201", major="软件工程", class_name="软件工程2201班")
    other = load_program(se, need_progress=True)
    assert other.plan.minimum == 158 and "还差 8 学分" in program_answer(other)[0]
    assert not load_program(se.model_copy(update={"major": "计算机科学与技术"}), need_progress=True).plan


def test_inconsistent_threshold_cannot_generate_high_risk():
    data = student(purpose="risk", term="2026-2", signal={
        "version": "integration-demo-v1", "level": "high", "conditions": [
            dict(field="absence_count", operator=">=", threshold=1, actual_value=1, status="hit"),
        ],
    })
    text, complete = risk_answer(data)
    assert not complete and "高风险" not in text and "来源无法核对" in text


def test_published_source_uses_own_version_and_locator():
    data = student(purpose="risk", term="2026-2", signal={
        "version": "document-" + "a"*32, "level": "medium", "conditions": [
            dict(field="absence_count", operator=">=", threshold=7, actual_value=7, status="hit",
                 rule_id="FH_DOC_001", rule_level="medium", locator="第 2 页"),
        ],
    })
    text, _ = risk_answer(data)
    assert "第 2 页" in text and "中风险" in text and "第二条" not in text
    data.signal.conditions[0].locator = None
    text, _ = risk_answer(data)
    assert "中风险" not in text and "来源无法核对" in text
