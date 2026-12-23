import json

import httpx
from fastapi.testclient import TestClient

from Backend.changfeng.main import create_app
from Backend.changfeng.tests.test_intent_preview import allow_review, chat, settings


QUESTION = "张晨本学期的学业情况怎么样？"


def test_basic_answers_use_only_the_fields_of_each_resolved_task():
    from Backend.changfeng.harness import StudentBranch, StudentProfile, TaskExecution
    from Backend.changfeng.turn import format_academic
    from Backend.intent.models import IntentTask, QuerySpec

    profile = StudentProfile(student_id="S001", major="计算机", class_name="计科一班")
    execution = TaskExecution("t1", "xuehai", (StudentBranch("xh:S001", "answered", data=profile),))
    for field, expected in (("class_name", "班级为计科一班。"), ("major", "专业为计算机。")):
        task = IntentTask(id="t1", intent="student_lookup", target="data_engine",
                          query=QuerySpec(operation="query", scope="named_student", requested_fields=[field]))
        lines, status, _, _ = format_academic(execution, task, "查张晨的班级，再查李欣悦的专业")
        assert lines == [expected] and status == "answered"


class AcademicService:
    def __init__(self):
        self.visible = {"S001", "S002"}
        self.overview_calls = []
        self.terms = []
        self.fail = set()

    async def __call__(self, request):
        assert request.headers["Authorization"] == "Bearer service-token"
        body = json.loads(request.content)
        assert body["counselor_id"] == "academic-owner"
        action = request.url.path.rsplit("/", 1)[-1]
        if action == "resolve":
            assert body["student_ref"] in {"张晨", "S001"}
            return httpx.Response(200, json={"student_ids": sorted(self.visible)})
        if action == "visibility":
            return httpx.Response(200, json={"student_ids": sorted(self.visible.intersection(body["student_ids"]))})
        assert action == "overview"
        student_id = body["student_id"]
        self.overview_calls.append(student_id)
        self.terms.append(body["period"])
        if student_id in self.fail:
            raise httpx.ReadTimeout("test timeout", request=request)
        return httpx.Response(200, json={
            "student_id": student_id, "name": "张*", "class_name": f"班级{student_id[-1]}",
            "term": "2026-autumn", "requested_term": "2026-autumn", "period_matches": True,
            "source_kind": "mock", "data_as_of": "2026-11-18", "average_score": 86.25,
            "gpa": None, "earned_credits": 22, "expected_credits": 24, "absence_count": 0,
            "failed_courses": ["计算机网络"], "missing_fields": [],
        })


def academic_chat(tmp_path, service):
    config = settings(
        tmp_path, academic_base_url="http://academic-test", academic_harness_token="service-token",
        academic_counselor_map={"preview_teacher": "academic-owner"},
    )
    return TestClient(create_app(
        config, semantic_review=allow_review, academic_transport=httpx.MockTransport(service),
    ))


def test_academic_chat_partial_replay_and_permission_revocation(tmp_path):
    service = AcademicService()
    service.fail.add("S002")
    with academic_chat(tmp_path, service) as client:
        send = chat(client)
        clarification = send("这位同学本学期的学业情况怎么样？", "1")
        assert clarification["status"] == "needs_info"
        assert not service.overview_calls
        second = send("张晨", "2")
        assert second["status"] == "partial"
        assert "86.25" in second["reply"]["text"]
        assert "有一位匹配学生的学业查询暂未完成" in second["reply"]["text"]
        assert "academic_subject_refs" not in second
        assert "S001" not in second["reply"]["text"]
        assert sorted(service.overview_calls) == ["S001", "S002"]
        assert service.terms == ["current", "current"]
        assert send("张晨", "2") == second
        assert len(service.overview_calls) == 2

        rewritten = send("把上条答复改成能发给学生的话", "3")
        assert "86.25" in rewritten["reply"]["text"]
        service.visible.remove("S001")
        assert send("张晨", "2")["status"] == "denied"
        assert send("把上条答复改成能发给学生的话", "3")["status"] == "denied"


def test_academic_unavailable_and_no_authorized_match(tmp_path):
    service = AcademicService()
    service.visible = {"S001"}
    service.fail.add("S001")
    with academic_chat(tmp_path, service) as client:
        send = chat(client)
        failed = send(QUESTION, "1")
        assert failed["status"] == "unavailable"
        assert "学海暂时无法" in failed["notice"]
        service.visible.clear()
        missing = send(QUESTION, "2")
        assert missing["status"] == "no_evidence"
        assert "当前可查范围内未找到" in missing["reply"]["text"]
