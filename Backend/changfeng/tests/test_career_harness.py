import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from Backend.changfeng.career import CareerRecommendation, EvidenceRef, preparation_options
from Backend.changfeng.main import create_app
from Backend.changfeng.reply_model import ReplyInterpretation
from Backend.changfeng.tests.test_harness import AcademicService
from Backend.changfeng.tests.test_intent_preview import allow_review, chat, settings


QUESTION = "给张晨一些就业建议"


class CareerFixture:
    def __init__(self):
        self.visible = {"S001", "S002"}
        self.calls = []
        self.fail = set()
        self.fail_recruitment = False

    async def __call__(self, request):
        assert request.headers["Authorization"] == "Bearer career-token"
        body = json.loads(request.content)
        assert body["counselor_id"] == "career-owner"
        action = request.url.path.rsplit("/", 1)[-1]
        if action == "visibility":
            return httpx.Response(200, json={"student_ids": sorted(self.visible.intersection(body["student_ids"]))})
        if action == "resolve":
            assert body["student_ref"] in {"张晨", "S001"}
            return httpx.Response(200, json={
                "student_ids": sorted(self.visible),
                "class_names": {key: f"就业班级{key[-1]}" for key in self.visible},
            })

        assert action == "recommendations"
        student_id = body["student_id"]
        self.calls.append(student_id)
        if student_id in self.fail:
            return httpx.Response(503)
        job = {
            "job": {"job_id": "backend", "title": "Java 平台开发", "closes_on": "2026-06-15"},
            "company": {"name": "样例企业"}, "decision": "eligible", "missing_fields": [],
        }
        pending = {
            "job": {"job_id": "qa", "title": "接口自动化测试", "closes_on": "2026-06-15"},
            "company": {"name": "样例公司"}, "decision": "needs_confirmation", "missing_fields": ["certificate_ids"],
        }
        return httpx.Response(200, json={
            "status": "partial" if self.fail_recruitment else "complete",
            "as_of": "2026-05-01", "data_source": "mock", "dataset_version": "2.0.0",
            "profile": {
                "student_id": student_id, "profile_id": "profile", "name": "张晨", "major": "计科",
                "degree": "本科", "graduation_year": 2026, "skills": ["Java"], "preferences": None,
            },
            "alumni": {
                "status": "ok", "direction_counts": [{"label": "Java 后端", "case_count": 1}],
                "cases": {"case1": {"graduation_year": 2024, "similarity": 80, "destinations": [
                    {"type": "就业", "organization": "案例企业", "position": "Java 开发", "city": "西安"},
                ]}},
            },
            "recruitment": {
                "status": "unavailable" if self.fail_recruitment else "ok",
                "eligible_job_count": 1, "pending_job_count": 1, "ranked_jobs": [{"match": job, "score": 85}],
                "unranked_jobs": [], "pending_jobs": [pending],
            },
            "advice": {"status": "rule_based", "items": [
                {"title": "可探索方向", "text": "比较案例。", "source_refs": [
                    {"type": "profile", "id": "profile"}, {"type": "case", "id": "case1"},
                ]},
                {"title": "核实证书", "text": "查看测试岗位要求。", "source_refs": [{"type": "job", "id": "qa"}]},
                {"title": "无效建议", "text": "不应展示。", "source_refs": [{"type": "case", "id": "not-in-result"}]},
            ]},
        })


def test_career_skill_selection_needs_matching_sources_and_a_simple_question():
    response = asyncio.run(CareerFixture()(httpx.Request(
        "POST", "http://career-test/recommendations", headers={"Authorization": "Bearer career-token"},
        json={"counselor_id": "career-owner", "student_id": "S001"},
    )))
    data = CareerRecommendation.model_validate(response.json())
    assert preparation_options(data, QUESTION) == ("", ())
    data.advice.items[0].source_refs[1] = EvidenceRef(type="job", id="backend")
    assert preparation_options(data, QUESTION) == ("Java 平台开发", ("Java", "核对岗位要求"))
    for detail in ("往届案例", "哪些企业招人", "面试怎么办", "哪些岗位需要确认"):
        assert preparation_options(data, QUESTION + "，" + detail) == ("", ())
    data.recruitment.ranked_jobs[0].match.decision = "needs_confirmation"
    assert preparation_options(data, QUESTION) == ("", ())


def setup(tmp_path, career, academic=None, *, reply_model=None):
    academic_config = {
        "academic_base_url": "http://academic-test", "academic_harness_token": "service-token",
        "academic_counselor_map": {"preview_teacher": "academic-owner"},
    } if academic else {}
    app = create_app(
        settings(
            tmp_path, career_base_url="http://career-test", career_harness_token="career-token",
            career_counselor_map={"preview_teacher": "career-owner"}, **academic_config,
        ),
        semantic_review=allow_review, reply_model=reply_model, career_transport=httpx.MockTransport(career),
        academic_transport=httpx.MockTransport(academic) if academic else None,
    )
    return TestClient(app)


def test_short_evidence_retains_limits_and_does_not_change_display_or_sources(tmp_path):
    career = CareerFixture()
    career.visible = {"S001"}
    captured = []

    async def generate(question, evidence):
        assert "张晨" not in question
        item, = evidence
        captured.append(item.text)
        return ReplyInterpretation(summary="请先核实证书要求。", evidence_ids=[item.id])

    with setup(tmp_path, career, reply_model=generate) as client:
        send = chat(client)
        reply = send(QUESTION, "1")["reply"]
        assert "岗位来自模拟快照" in reply["text"]
        assert all(part in reply["text"] for part in ("匹配度 85", "样例企业", "案例企业", "待核实证书"))
        assert len(reply["citations"]) == 3
        compact, = captured
        assert all(part in compact for part in (
            "Mock 数据快照", "Java 平台开发", "待核实证书", "待补充意向",
        ))
        assert all(part not in compact for part in ("就业班级", "张晨", "匹配度", "样例企业", "案例企业", "无效建议", "S001", "比较案例。"))
        assert "比较案例。" in reply["text"]
        send("给张晨一些就业建议，参考哪些往届案例和企业？", "2")
        assert len(captured) == 2
        assert "案例企业" in captured[-1] and "样例企业" in captured[-1] and "比较案例。" in captured[-1]


def test_namesakes_keep_both_results_without_sending_mixed_profiles_to_model(tmp_path):
    captured = []

    async def generate(question, evidence):
        captured.append(evidence)

    with setup(tmp_path, CareerFixture(), reply_model=generate) as client:
        reply = chat(client)(QUESTION, "namesakes")["reply"]
        assert all(label in reply["text"] for label in ("就业班级1", "就业班级2"))
        assert len(reply["citations"]) == 6
        assert not captured


def test_one_read_per_authorized_student_for_repeated_questions(tmp_path):
    academic, career = AcademicService(), CareerFixture()
    with setup(tmp_path, career, academic) as client:
        send = chat(client)
        first = send("张晨同学这学期的绩点是多少？学分修够了吗？", "1")
        assert sorted(academic.overview_calls) == ["S001", "S002"]
        assert academic.terms == ["current", "current"]
        assert first["reply"]["text"].count("样例课程平均分") == 2
        second = send("张晨有哪些岗位可选？如果没有匹配岗位，给他一些求职建议。", "2")
        assert sorted(career.calls) == ["S001", "S002"]
        assert "请问是哪位" not in second["reply"]["text"]
        assert len(second["reply"]["citations"]) == 6


def test_career_harness_splits_same_names_and_rechecks_replay(tmp_path):
    career = CareerFixture()
    with setup(tmp_path, career) as client:
        send = chat(client)
        result = send(QUESTION, "1")
        text = result["reply"]["text"]
        assert "就业班级1" in text and "就业班级2" in text
        assert sorted(career.calls) == ["S001", "S002"]
        assert "条件待核实的岗位 1 个" in text and "待核实证书" in text
        assert "无效建议" not in text
        refs = result["reply"]["citations"]
        assert len({ref["source_ref"] for ref in refs}) == len(refs) == 6
        assert "protected_subject_refs" not in result and "S001" not in json.dumps(refs)
        assert send(QUESTION, "1") == result and len(career.calls) == 2
        rewritten = send("把上条答复改成能发给学生的话", "2")
        assert rewritten["reply"]["citations"] == refs
        career.visible.remove("S001")
        assert send(QUESTION, "1")["status"] == "denied"
        assert send("把上条答复改成能发给学生的话", "2")["status"] == "denied"


def test_mixed_academic_and_career_keep_independent_results(tmp_path):
    academic, career = AcademicService(), CareerFixture()
    academic.visible = career.visible = {"S001"}
    career.fail_recruitment = True
    with setup(tmp_path, career, academic) as client:
        send = chat(client)
        result = send("张晨本学期的学业情况怎么样？再给张晨一些就业建议", "1")
        text = result["reply"]["text"]
        assert result["status"] == "partial"
        assert "86.25" in text and "往届案例" in text and "招聘岗位暂不可用" in text
        assert "Java 平台开发" not in text
        assert any(ref["type"] == "career_case" for ref in result["reply"]["citations"])
        assert academic.overview_calls == career.calls == ["S001"]
        career.fail.add("S001")
        failure = send("他有什么就业建议？", "2")
        assert failure["status"] == "unavailable" and "鹏程暂时无法" in failure["notice"]


@pytest.mark.parametrize("fault", ["academic", "career", "both", "absent"])
def test_joint_failure_only_retains_verified_branch(tmp_path, fault):
    academic, career = AcademicService(), CareerFixture()
    academic.visible = career.visible = {"S001"}
    if fault in ("academic", "both"):
        academic.fail.add("S001")
    if fault in ("career", "both"):
        career.fail.add("S001")
    model = AsyncMock()
    with setup(tmp_path, career, None if fault == "absent" else academic, reply_model=model) as client:
        send = chat(client)
        question = "查张晨的学业情况，同时给出就业建议"
        result = send(question, "1")
        assert send(question, "1") == result
        assert academic.overview_calls == ([] if fault == "absent" else ["S001"])
        assert career.calls == ["S001"]
        model.assert_not_awaited()
        if fault == "both":
            assert result["status"] == "unavailable" and not result.get("reply")
        else:
            text = result["reply"]["text"]
            assert result["status"] == "partial" and "暂" in text
            assert ("86.25" in text) == (fault == "career")
            assert ("Java 平台开发" in text) == (fault != "career")
            assert bool(result["reply"]["citations"]) == (fault != "career")
            assert "样例累计" not in text and "联调样例" not in text


def test_joint_disjoint_student_ids_prevent_combined_summary(tmp_path):
    academic, career = AcademicService(), CareerFixture()
    academic.visible, career.visible = {"S001"}, {"S002"}
    model = AsyncMock()
    with setup(tmp_path, career, academic, reply_model=model) as client:
        result = chat(client)("张晨的学业表现和就业建议", "1")
        text = result["reply"]["text"]
        assert "班级1" in text and "就业班级2" in text
        model.assert_not_awaited()


def test_joint_authorization_and_reads_are_concurrent_and_repeat_is_idempotent(tmp_path):
    academic, career = AcademicService(), CareerFixture()
    academic.visible = career.visible = {"S001"}
    both = asyncio.Event()
    started = set()

    def observe(service):
        async def handle(request):
            if request.url.path.endswith("/resolve"):
                started.add(request.url.host)
                if len(started) == 2:
                    both.set()
                await asyncio.wait_for(both.wait(), timeout=1.0)
            return await service(request)
        return handle

    with setup(tmp_path, observe(career), observe(academic)) as client:
        send = chat(client)
        question = "张晨的就业方向和学业情况"
        result = send(question, "pair")
        assert "Java 平台开发" in result["reply"]["text"] and "86.25" in result["reply"]["text"]
        assert send(question, "pair") == result
        assert academic.overview_calls == career.calls == ["S001"]
        career.visible = set()
        replay = send(question, "pair")
        assert replay["status"] == "denied" and not replay.get("reply")


@pytest.mark.parametrize("scenario", ["valid", "other_profile", "period_mismatch", "other_student"])
def test_explicit_fact_advice_sections_require_a_verified_record_and_cited_profile(tmp_path, scenario):
    academic, career = AcademicService(), CareerFixture()
    academic.visible = {"S001"}
    career.visible = {"S002"} if scenario == "other_student" else {"S001"}

    async def academic_response(request):
        response = await academic(request)
        if scenario == "period_mismatch" and request.url.path.endswith("/overview"):
            return httpx.Response(200, json={**response.json(), "period_matches": False})
        return response

    async def career_response(request):
        response = await career(request)
        if request.url.path.endswith("/recommendations"):
            data = response.json()
            profile_id = "different" if scenario == "other_profile" else "profile"
            data["advice"]["items"].append({
                "title": "面谈建议", "text": "可以先准备一个课程设计案例。",
                "source_refs": [{"type": "profile", "id": profile_id}],
            })
            return httpx.Response(200, json=data)
        return response

    with setup(tmp_path, career_response, academic_response) as client:
        result = chat(client)("张晨本学期的缺勤情况和求职准备，请把事实和建议分开列", "1")
        text = result["reply"]["text"]
        if scenario == "valid":
            assert "已知事实（学海" in text and "缺勤 0 次。" in text
            assert "求职建议（鹏程" in text and "可以先准备一个课程设计案例。 [1]" in text
            citation, = result["reply"]["citations"]
            assert citation["type"] == "career_profile"
            assert "模型解读暂不可用" not in text
        else:
            assert "已知事实（学海" not in text
            if scenario == "other_profile":
                assert "可以先准备一个课程设计案例" not in text
