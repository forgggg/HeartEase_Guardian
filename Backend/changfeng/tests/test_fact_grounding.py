"""The same facts should survive extraction, summary selection, and fallbacks."""
import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from Backend.changfeng.academic import academic_facts
from Backend.changfeng.career import CareerRecommendation, format_recommendation
from Backend.changfeng.harness import AcademicOverview
from Backend.changfeng.reply_model import Evidence, TextReplyModel, interpret
from Backend.changfeng.tests.test_career_harness import CareerFixture
from Backend.intent.models import IntentTask


def academic(question, *, period="本学期", **changes):
    row = dict(student_id="S001", name="张*", class_name="一班", term="2026-2",
               requested_term="2026-autumn", period_matches=True, source_kind="mock",
               data_as_of="2026-11-16", average_score=89.56, gpa=3.6, earned_credits=20.5,
               expected_credits=22, absence_count=0, failed_courses=[], missing_fields=[])
    task = IntentTask(id="t", intent="academic_review", target="xuehai", known_fields={"time_range": period})
    details, partial, choices = academic_facts(AcademicOverview(**{**row, **changes}), task, question)
    return "\n".join(details), partial, choices


def test_academic_overview_uses_course_data_only_for_the_matching_term():
    record = dict(
        rank="28/96", cet4=528, late_count=1, leave_count=1,
        courses=[{"course_name": "数据库原理", "credits": 4, "score": 79.8, "passed": True}],
    )
    text, partial, _ = academic("张晨的学习情况如何？", **record)
    assert not partial
    assert all(s in text for s in ("28/96", "四级 528", "迟到 1 次", "请假 1 次", "数据库原理", "79.8 分"))
    text, partial, _ = academic("各科成绩和班级排名", **record)
    assert partial and "未标明排名范围" in text and "没有逐门" not in text
    text, _, _ = academic("只查绩点", **record)
    assert all(s not in text for s in ("数据库原理", "排名", "四级"))
    text, partial, _ = academic("上学期的学习情况", period="上学期", period_matches=False, **record)
    assert partial and "数据库原理" not in text and "28/96" not in text


def test_absent_attendance_cannot_become_zero_even_with_a_source_default():
    for changes in ({"absence_count": None}, {"missing_fields": ["attendance"]}):
        text, partial, choices = academic("这个学期缺勤几次？", **changes)
        assert partial and "缺勤 0 次" not in text and "原始考勤" in choices[0]
    _, partial, choices = academic("这个学期缺勤几次？")
    assert not partial and choices == ("缺勤 0 次。",)


def test_exact_differences_only_for_the_requested_term():
    question = "平均分距离90分还差多少，学分差多少？"
    text, _, choices = academic(question)
    assert "0.44 分" in text and "1.5 学分" in text and all(s in text for s in choices)
    text, partial, choices = academic(question, period="上学期", period_matches=False)
    assert partial and "还差" not in text and len(choices) == 1
    assert "上学期" in choices[0] and "89.56" not in choices[0]


@pytest.mark.parametrize("question,expected", [
    ("均分能当单科成绩吗", "不能当作单科分数"),
    ("我想知道班级排名", "不能根据个人均分推算"),
    ("本学期学分可以等同于毕业学分吗", "累计有效学分"),
])
def test_summary_cannot_infer_unavailable_data(question, expected):
    text, partial, _ = academic(question)
    assert partial and expected in text


def test_unknown_pass_status_is_not_a_pass():
    text, partial, _ = academic("有没有没过的课", missing_fields=["course_pass_status"])
    assert partial and "待核实" in text and "未发现未通过" not in text


@pytest.fixture
def recommendation():
    request = httpx.Request("POST", "http://career-test/recommendations",
                            headers={"Authorization": "Bearer career-token"},
                            json={"counselor_id": "career-owner", "student_id": "S001"})
    return CareerRecommendation.model_validate(asyncio.run(CareerFixture()(request)).json())


def test_company_totals_include_unranked_but_never_pending(recommendation):
    r = recommendation.recruitment
    second = r.ranked_jobs[0].match.model_copy(deep=True)
    second.job.job_id = "unranked"
    r.unranked_jobs.append(second)
    r.eligible_company_count, r.eligible_job_count = 1, 2
    assert r.company_breakdown() == [("样例企业", 2)]
    text, _, brief, choices = format_recommendation(
        recommendation, "", "t", [], include_companies=True, question="有哪些企业和岗位待核实？")
    assert "岗位 2 个，涉及 1 家企业" in text and "样例企业（2 个）" in text
    assert "待核实证书" in text and "未计入" in text
    assert all(item in brief for item in choices)


@pytest.mark.parametrize("conflict", ["pending", "company", "duplicate", "invalid_decision", "unavailable"])
def test_inconsistent_recruitment_suppresses_unsupported_advice(recommendation, conflict):
    r = recommendation.recruitment
    if conflict == "pending":
        r.pending_job_count = 0
    elif conflict == "company":
        r.eligible_company_count = 3
    elif conflict == "duplicate":
        r.pending_jobs[0].job.job_id = r.ranked_jobs[0].match.job.job_id
    elif conflict == "invalid_decision":
        r.ranked_jobs[0].match.decision = "needs_confirmation"
    else:
        r.status = "unavailable"
    refs = []
    text, partial, brief, _ = format_recommendation(recommendation, "", "t", refs)
    assert partial and r.company_breakdown() is None
    assert "案例企业" in text and "岗位 0 个" not in text
    for value in ("Java 平台开发", "查看测试岗位要求"):
        assert value not in text and value not in brief
    assert not any(ref.type == "career_job" for ref in refs)


def test_explicit_zero_is_different_from_a_failed_query(recommendation):
    r = recommendation.recruitment
    r.eligible_company_count = r.eligible_job_count = 0
    r.ranked_jobs.clear()
    text, _, _, _ = format_recommendation(recommendation, "", "t", [])
    assert "岗位 0 个" in text and "案例企业" in text and "暂不可用" not in text


def test_degree_cannot_prove_certificate_or_hiring_status(recommendation):
    text, _, _, _ = format_recommendation(
        recommendation, "", "t", [], question="学分代表拿到证书了吗？简历投出去了吗？能保证录用吗？")
    assert "持证情况待核实" in text and "不能保证录用" in text and "核对投递回执" in text


def test_detailed_career_summary_only_accepts_source_choices():
    options = ("符合条件的岗位 2 个。", "涉及 1 家企业。")
    item = Evidence("t", "鹏程", "\n".join(options), options)
    assert item.render([1, 2]) == "".join(options)
    with pytest.raises(ValueError):
        item.render("只有 1 个岗位")
    with pytest.raises(ValueError):
        Evidence("t", "鹏程", options[0], options).render([2])
    client = AsyncMock()
    client.complete_json.return_value = '{"t":[2]}'
    assert asyncio.run(interpret(TextReplyModel(client), "企业有几家", [item], "r")) == options[1]


@pytest.mark.parametrize("answer", ["绩点 89.56。", "全勤。", "没有缺勤。", "已代投简历。"])
def test_summary_cannot_borrow_numbers_or_invent_status(answer):
    with pytest.raises(ValueError):
        Evidence("t", "学海", "平均分 89.56。绩点 3.6。考勤数据未提供。").render(answer)
