"""Short answers must retain the same facts, authorization, and evidence links."""
import asyncio
import json

import httpx
import pytest

from Backend.changfeng.academic import academic_brief, academic_facts
from Backend.changfeng.career import CareerRecommendation, Requirements, career_brief, confirmed_skills, format_recommendation
from Backend.changfeng.harness import AcademicOverview, StudentBranch, TaskExecution
from Backend.changfeng.turn import joint_brief
from Backend.changfeng.tests.test_career_harness import CareerFixture, setup
from Backend.changfeng.tests.test_intent_preview import chat
from Backend.intent.models import IntentTask


def overview(**changes):
    values = dict(student_id="S001", name="陈*", class_name="甲班", term="2026-2", requested_term=None,
                  source_kind="mock", data_as_of="2026-11-02", average_score=87.6, gpa=3.4,
                  period_matches=True, earned_credits=16, expected_credits=18,
                  absence_count=None, missing_fields=["attendance"], failed_courses=[])
    return AcademicOverview(**{**values, **changes})


def summarize(text, **changes):
    row = overview(**changes)
    task = IntentTask(id="t", intent="academic_review", target="xuehai")
    details, _, focus = academic_facts(row, task, text)
    return academic_brief(row, task, text, details, focus)


def test_short_summary_does_not_repeat_identity_or_hide_missing_data():
    text = summarize("写句学期小结，注明未提供的信息")
    assert all(s in text for s in ("87.6", "3.4", "考勤数据未提供", "学分 16"))
    assert not any(s in text for s in ("陈*", "甲班", "S001", "缺勤 0"))
    assert text.count("。") == 1


def test_requested_two_lines_cover_both_questions():
    text = summarize("用两行说一下已获学分和挂科情况", failed_courses=["统计学"])
    credits, courses = text.splitlines()
    assert "16" in credits and "还差 2" in credits and "统计学" in courses
    assert "绩点" not in text


def test_wrong_period_never_prints_unrelated_grades_in_short_answer():
    text = summarize("上学期成绩怎么样", period_matches=False)
    assert "无法据此评价" in text and "87.6" not in text and "3.4" not in text


class Jobs(CareerFixture):
    def __init__(self):
        super().__init__()
        self.visible = {"S001"}
        self.changed = False
        self.changed_profile = False

    async def __call__(self, request):
        response = await super().__call__(request)
        if not request.url.path.endswith("/recommendations") or response.status_code != 200:
            return response
        value = response.json()
        value["profile"].update(skills=["SQL", "Java"], skill_ids=["sql", "java"])
        match = value["recruitment"]["ranked_jobs"][0]["match"]
        match.update(matched_conditions=["skill_ids"])
        match["job"].update(requirements={"required_skill_ids": ["java"]}, duties=["实现数据导入"])
        if self.changed_profile:
            value["profile"]["major"] = "新专业"
        if self.changed:
            match["job"]["title"] = "新名称"
        value["advice"]["items"] = [
            {"title": "当前可投岗位", "text": "先核对岗位要求。", "source_refs": [
                {"type": "profile", "id": "profile"}, {"type": "job", "id": "backend"}]}]
        return httpx.Response(200, json=value)


@pytest.fixture
def jobs():
    request = httpx.Request("POST", "http://career-test/recommendations",
                            headers={"Authorization": "Bearer career-token"},
                            json={"counselor_id": "career-owner", "student_id": "S001"})
    return CareerRecommendation.model_validate(asyncio.run(Jobs()(request)).json())


def test_skill_evidence_requires_exact_eligible_match(jobs):
    match = jobs.recruitment.ranked_jobs[0].match
    assert confirmed_skills(jobs.profile, match) == ("Java",)
    answer, _ = career_brief(jobs, "学生技能对应哪些岗位？")
    assert "Java" in answer and "SQL" not in answer and "接口自动化测试" not in answer
    match.matched_conditions = []
    assert career_brief(jobs, "哪些岗位与技能匹配？") is None
    match.matched_conditions = ["skill_ids"]
    match.job.requirements = Requirements(required_skill_ids=["python"])
    assert not confirmed_skills(jobs.profile, match)
    jobs.profile.skill_ids = ["sql", "python"]
    assert not confirmed_skills(jobs.profile, match)


def test_action_list_uses_duties_of_verified_job_only(jobs):
    question = "求职准备给我两条行动建议"
    answer, matches = career_brief(jobs, question)
    assert len(matches) == 1 and "实现数据导入" in answer
    assert "\n1." in answer and "\n2." in answer
    jobs.recruitment.status = "unavailable"
    assert career_brief(jobs, question) is None


DRAFT = "把刚才的建议改成我能直接发给学生的两句话。"


def test_draft_rereads_only_the_previous_subject_and_never_exposes_an_id(tmp_path):
    source = Jobs()
    with setup(tmp_path, source) as client:
        send = chat(client)
        send("张晨有哪些合适的岗位？", "first")
        result = send(DRAFT, "second")
        assert result["status"] == "answered" and source.calls == ["S001", "S001"]
        text = result["reply"]["text"]
        assert text.count("。") == 2 and "Java 平台开发" in text and "最新招聘公告" in text
        assert "S001" not in text and "张晨" not in text and "已发送" not in text
        assert [ref["type"] for ref in result["reply"]["citations"]] == ["career_profile", "career_job"]
        assert send(DRAFT, "second") == result and len(source.calls) == 2
        source.visible.clear()
        assert send(DRAFT, "second")["status"] == "denied"


@pytest.mark.parametrize("failure", ["revoke", "offline", "change", "profile"])
def test_draft_cannot_fall_back_to_an_old_or_different_job(tmp_path, failure):
    source = Jobs()
    with setup(tmp_path, source) as client:
        send = chat(client)
        send("张晨有哪些合适的岗位？", "first")
        if failure == "revoke":
            source.visible.clear()
        elif failure == "offline":
            source.fail.add("S001")
        elif failure == "profile":
            source.changed_profile = True
        else:
            source.changed = True
        result = send(DRAFT, "second")
        assert result["status"] != "answered"
        assert not any(s in json.dumps(result, ensure_ascii=False) for s in ("Java 平台开发", "新名称", "新专业", "张晨"))


def test_missing_preference_does_not_imply_the_student_chose_a_past_destination(jobs):
    jobs.profile.preferences = None
    text, _, _, choices = format_recommendation(
        jobs, "甲班", "scope", [], question="和往届同学的就业方向有什么共同点？", include_cases=True,
    )
    assert "无法确认" in text and "不能据此推断个人意向" in text and not choices


def test_two_jobs_requested_is_not_two_actions(jobs):
    assert career_brief(jobs, "请推荐两个求职岗位") is None


def test_interview_examples_need_two_verified_skills_for_the_role(jobs):
    request = "准备平台开发面试，举哪两项技能？"
    assert career_brief(jobs, request) is None
    top = jobs.recruitment.ranked_jobs[0].match
    top.job.requirements.required_skill_ids.append("sql")
    text, matched = career_brief(jobs, request)
    assert matched == [top] and "Java" in text and "SQL" in text and "实现数据导入" in text
    assert "练习项目" in text
    assert career_brief(jobs, "准备嵌入式面试，举哪两项技能？") is None


def joint(jobs, question, *, two=False, reverse=False, change_ref=None, **fields):
    ac = StudentBranch("xh:S001", "answered", overview(**fields))
    tasks = [IntentTask(id="a", intent="academic_review", target="xuehai"),
             IntentTask(id="c", intent="career_advice", target="pengcheng")]
    refs = []
    format_recommendation(jobs, "甲班", "scope", refs, question=question)
    executions = {
        "a": TaskExecution("a", "academic", (ac, ac) if two else (ac,)),
        "c": TaskExecution("c", "career", (StudentBranch("pc:S001", "answered", jobs, "甲班"),)),
    }
    if change_ref:
        change_ref(refs)
    answer = joint_brief(question, tasks[::-1] if reverse else tasks, executions, refs)
    return (answer.render(), answer.citations) if answer else None


def test_joint_sms_is_only_the_requested_draft_with_verified_job(jobs):
    question = "写一条短信，简短说下成绩和求职行动，不要替我发送"
    text, refs = joint(jobs, question)
    assert "未发送" in text and "87.6" in text and "Java 平台开发" in text
    assert "张晨" not in text and "甲班" not in text and "SQL" not in text
    assert [c.type for c in refs] == ["career_profile", "career_job"]
    assert joint(jobs, question, two=True) is None
    assert joint(jobs, question, student_id="S002") is None
    assert joint(jobs, question, period_matches=False) is None
    assert joint(jobs, question, average_score=None) is None
    jobs.recruitment.ranked_jobs[0].match.matched_conditions = []
    assert joint(jobs, question) is None


def test_credits_do_not_imply_certificate_eligibility(jobs):
    question = "学分能证明持有岗位所需的证书吗？"
    text, refs = joint(jobs, question)
    assert "不能证明" in text and "待核实" in text and "16" in text
    assert [c.type for c in refs] == ["career_profile"]
    jobs.profile.certificates = ["四级"]
    text, _ = joint(jobs, question)
    assert "四级" in text and "核验" in text and "符合" not in text


@pytest.mark.parametrize("period_matches", [False, True])
def test_wrong_period_suppresses_other_grades_even_when_metadata_conflicts(period_matches):
    from Backend.changfeng.turn import format_academic

    row = overview(requested_term="2026-spring", period_matches=period_matches, failed_courses=["高等数学"])
    task = IntentTask(id="t", intent="academic_review", target="xuehai", known_fields={"time_range": "上学期"})
    question = "上学期成绩怎么样？也给个就业建议。"
    facts, partial, choices = academic_facts(row, task, question)
    assert partial and list(choices) == facts
    branches = (StudentBranch("xh:S001", "answered", row),
                StudentBranch("xh:S002", "answered", row.model_copy(update={"student_id": "S002", "class_name": "乙班"})))
    lines, status, refs, options = format_academic(
        TaskExecution("t", "academic", branches), task, question, allow_brief=False,
    )
    assert status == "partial" and not options and refs == ["xh:S001", "xh:S002"]
    assert "甲班" in lines[0] and "乙班" in lines[1]
    for line in facts + lines:
        assert "上学期" in line and "2026-2" in line and "成绩单" in line
        assert not any(value in line for value in ("87.6", "3.4", "高等数学", "16 学分"))


@pytest.mark.parametrize("term,requested", [("2025-1", "2025-spring"), ("2025-2", "2025-autumn")])
def test_academic_period_aliases_support_real_historical_records(term, requested):
    row = overview(term=term, requested_term=requested, missing_fields=[], absence_count=1)
    task = IntentTask(id="t", intent="academic_review", target="xuehai", known_fields={"time_range": "上学期"})
    facts, partial, choices = academic_facts(row, task, "上学期的成绩怎么样？")
    assert not partial and "87.6" in choices[0] and not any("未查到" in s for s in facts)


COMPARE = "学生的求职方向和往届同学有什么共同点？"


def compare_alumni(jobs, *, question=COMPARE):
    refs = []
    text, incomplete, _, choices = format_recommendation(
        jobs, "甲班", "scope", refs, question=question, include_cases=True, allow_brief=True,
    )
    return text, refs, incomplete, choices


def test_alumni_comparison_limits_inferences_and_uses_matching_links(jobs):
    jobs.profile.preferences = None
    jobs.recruitment.ranked_jobs[0].match.job.duties = ["配置质量检查"]
    case = jobs.alumni.cases["case1"]
    case.destinations[0].position = "测试工程师"
    jobs.alumni.cases["duplicate"] = case.model_copy(deep=True)
    text, refs, incomplete, choices = compare_alumni(jobs)
    assert not incomplete and not choices
    assert "无法确认" in text and "检查结果" in text and "Java" in text
    assert "1 个待核实" in text and "接口自动化测试" not in text
    assert text.count("测试工程师") == 1 and "2026-05-01" in text
    assert [ref.source_ref for ref in refs] == ["scope:profile:profile", "scope:job:backend", "scope:case:case1"]
    for n, ref in enumerate(refs, start=1):
        assert f"[{n}]" in text and ref.title.startswith(f"[{n}]")
    assert "测试工程师" in refs[-1].locator


@pytest.mark.parametrize("change", ["pending", "no_skills", "study", "offline", "preference", "compound"])
def test_alumni_comparison_does_not_invent_missing_links(jobs, change):
    from Backend.changfeng.career import Preferences

    question = COMPARE
    jobs.profile.preferences = None
    if change == "pending":
        jobs.recruitment.ranked_jobs[0].match.decision = "needs_confirmation"
    elif change == "no_skills":
        jobs.recruitment.ranked_jobs[0].match.matched_conditions = []
    elif change == "study":
        jobs.alumni.cases["case1"].destinations[0].type = "升学"
    elif change == "offline":
        jobs.alumni.status = "unavailable"
    elif change == "preference":
        jobs.profile.preferences = Preferences(role_ids=["backend"], city_ids=[])
    else:
        question += "哪些岗还要核实证书？"
    text, refs, incomplete, _ = compare_alumni(jobs, question=question)
    assert "实际就业去向包括" not in text
    if change == "preference":
        assert "未记录岗位意向" not in text
    if change == "offline":
        assert incomplete and all(c.type != "career_case" for c in refs)


@pytest.mark.parametrize("question,allowed", [
    ("在校期间的学业表现怎么样？", True),
    ("我想了解大学期间的总体学习情况。", True),
    ("在校期间只查排名。", False),
    ("只要在校期间的平均分。", False),
    ("上学期的学习情况怎么样？", False),
])
def test_whole_study_overview_can_include_a_labeled_term_only(question, allowed):
    row = overview()
    period = "大学期间" if "大学期间" in question else "在校期间"
    task = IntentTask(id="t", intent="academic_review", target="xuehai", known_fields={"time_range": period})
    facts, partial, choices = academic_facts(row, task, question)
    assert partial and list(choices) == facts and len(choices) == 1
    text = choices[0]
    assert ("87.6" in text) == allowed and "无法据此评价" in text
    if allowed:
        assert "2026-2" in text and "缺少考勤记录" in text and "其他学期" in text
    row.period_matches = False
    assert "87.6" not in academic_facts(row, task, question)[0][0]


def test_joint_focus_preserves_order_dates_and_exact_job_evidence(jobs):
    text, refs = joint(jobs, "先给求职方向，再查绩点，注明日期", reverse=True)
    assert text.index("就业建议") < text.index("学业记录")
    assert all(s in text for s in ("2026-11-02", "2026-05-01", "绩点 3.4", "考勤数据未提供",
                                    "实现数据导入", "Java", "待核实证书", "最新招聘公告"))
    assert not any(s in text for s in ("87.6", "学分", "SQL", "甲班", "张晨", "缺勤 0"))
    assert [c.source_ref for c in refs] == ["scope:profile:profile", "scope:job:backend", "scope:job:qa"]
    for i, ref in enumerate(refs, 1):
        assert ref.title.startswith(f"[{i}] ") and f"[{i}]" in text


def test_joint_pending_and_eligibility_are_separate(jobs):
    text, refs = joint(jobs, "学分还差多少？哪些岗位还不能列为符合？")
    assert "还差 2.0 学分" in text
    assert text.index("待核实证书") < text.index("Java 平台开发")
    assert "未计入符合条件的岗位" in text and "条件待核实" in refs[-1].locator
    jobs.recruitment.ranked_jobs.clear()
    jobs.recruitment.eligible_job_count = 0
    jobs.advice.items[0].source_refs = [r for r in jobs.advice.items[0].source_refs if r.type == "profile"]
    text, refs = joint(jobs, "学业怎么样，推荐什么岗位？")
    assert "没有已确认符合" in text and "检索新岗位" in text and "待核实" in text
    assert "Java 平台开发" not in text and len(refs) == 2
    jobs.recruitment.eligible_job_count = None
    assert joint(jobs, "学业怎么样，推荐什么岗位？") is None


def test_joint_never_promises_employment_or_makes_up_a_sector(jobs):
    text, _ = joint(jobs, "他的成绩可以保证录用吗，适合什么行业？")
    assert "不能保证录用" in text and "缺少行业适配依据" in text
    overview_text, _ = joint(jobs, "概括学业和就业情况，不要发给学生")
    assert "草稿" not in overview_text and "学业记录" in overview_text


@pytest.mark.parametrize("fault", ["conflict", "skills", "count", "unavailable", "missing_advice"])
def test_joint_avoids_unverified_recommendations(jobs, fault):
    jobs_data = jobs.recruitment
    if fault == "conflict":
        jobs_data.pending_jobs[0].job.job_id = jobs_data.ranked_jobs[0].match.job.job_id
    elif fault == "skills":
        jobs_data.ranked_jobs[0].match.matched_conditions = []
    elif fault == "count":
        jobs_data.eligible_job_count = 3
    elif fault == "unavailable":
        jobs_data.status = "unavailable"
    else:
        jobs.advice.items.clear()
    assert joint(jobs, "查成绩和就业方向") is None


@pytest.mark.parametrize("field", ["version", "locator", "source_ref"])
@pytest.mark.parametrize("kind", ["career_profile", "career_job"])
def test_forwarding_requires_matching_scope_and_snapshot(jobs, field, kind):
    def change_ref(refs):
        i = next(i for i, ref in enumerate(refs) if ref.type == kind)
        refs[i] = refs[i].model_copy(update={field: "different"})

    assert joint(jobs, "写一条可以直接发给他的均分和求职建议", change_ref=change_ref) is None


def test_failed_joint_draft_does_not_attach_source_records(tmp_path):
    from Backend.changfeng.tests.test_harness import AcademicService
    academic, career = AcademicService(), Jobs()
    academic.visible = {"S001"}
    career.fail.add("S001")
    with setup(tmp_path, career, academic) as client:
        result = chat(client)("张晨的均分与首选岗位，能给一段可直接发给他的建议吗？", "1")
        assert academic.overview_calls == ["S001"] and result["status"] == "partial"
        assert "未生成或发送草稿" in result["reply"]["text"]
        assert "86.25" not in result["reply"]["text"] and not result["reply"]["citations"]


@pytest.mark.parametrize("valid", [True, False])
def test_joint_model_selects_only_verified_action(tmp_path, valid):
    from Backend.changfeng.reply_model import ReplyInterpretation
    from Backend.changfeng.tests.test_harness import AcademicService

    academic, career = AcademicService(), Jobs()
    academic.visible = {"S001"}
    captured = []

    async def select(question, evidence):
        item, = evidence
        captured.append((question, item))
        text = item.render([2]) if valid else "可以承诺录用。"
        return ReplyInterpretation(summary=text, evidence_ids=[item.id])

    with setup(tmp_path, career, academic, reply_model=select) as client:
        result = chat(client)("张晨本学期的学业情况怎么样？再给他一些就业建议", "1")
    question, item = captured[0]
    assert item.single_action and "张晨" not in question and "86.25" not in item.text
    with pytest.raises(ValueError):
        item.render([1, 2])
    text = result["reply"]["text"]
    assert item.choices[1 if valid else 0] in text and "可以承诺录用" not in text
    assert "86.25" in text and "待核实证书" in text and "最新招聘公告" in text


def test_joint_case_examples_require_a_verified_anchor_and_distinct_outcomes(jobs):
    from Backend.changfeng.career import EvidenceRef

    jobs.advice.items[0].source_refs[-1] = EvidenceRef(type="case", id="case1")
    first = jobs.alumni.cases["case1"]
    jobs.alumni.cases["same"] = first.model_copy(deep=True)
    second = first.model_copy(deep=True)
    second.destinations[0].position = "测试开发"
    jobs.alumni.cases["case2"] = second
    question = "他本学期的成绩如何，有哪些往届就业案例可参考？"
    text, refs = joint(jobs, question)
    assert text.count("Java 开发") == 1 and "测试开发" in text and "往届去向仅供参考" in text
    assert [ref.source_ref for ref in refs] == ["scope:profile:profile", "scope:case:case1", "scope:case:case2"]
    first.destinations[0].type = "升学"
    assert joint(jobs, question) is None


def test_joint_attendance_and_eligibility_have_different_sources(jobs):
    text, _ = joint(jobs, "没看到他的出勤记录，还能推荐岗位吗？", absence_count=0)
    assert "不能记为零缺勤" in text and "仍可按就业画像查询岗位" in text
    assert "缺勤 0" not in text and "Java 平台开发" in text
    text, _ = joint(jobs, "本学期还差多少学分，哪些岗位还待核实证书？")
    assert "待核实证书" in text and "接口自动化测试" in text and "未计入" in text


@pytest.mark.parametrize("question", ["排名和求职建议", "要查毕业学分和招聘岗位", "学业成绩明细和求职建议",
                                      "想看上学期成绩，同时咨询就业方向"])
def test_brief_cannot_silently_drop_a_requested_detail(jobs, question):
    assert joint(jobs, question) is None


@pytest.mark.parametrize("fields, requested", [({}, None), ({"time_range": "上学期"}, None),
                                                ({"time_range": "本学期"}, "2026-autumn")])
def test_last_term_requires_both_the_intent_and_the_requested_record(fields, requested):
    task = IntentTask(id="t", intent="academic_review", target="xuehai", known_fields=fields)
    details, partial, focus = academic_facts(overview(requested_term=requested), task, "上学期的成绩和求职方向")
    assert partial and "无法据此评价" in details[0]
    assert all("87.6" not in item and "3.4" not in item for item in (*details, *focus))
