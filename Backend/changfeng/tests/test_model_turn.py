import json

import httpx
from fastapi.testclient import TestClient

from Backend.changfeng.main import create_app
from Backend.changfeng.reply_model import ReplyInterpretation
from Backend.changfeng.tests.test_chat import events
from Backend.changfeng.tests.test_harness import AcademicService
from Backend.changfeng.tests.test_intent_preview import chat, settings
from Backend.intent.models import Candidate, ModelResult
from Backend.moderation.review import SemanticResult


QUESTION = "张晨本学期的学业情况怎么样？"
GENERATED = "可以先核对未通过课程，再据此安排补修。"


def make_client(tmp_path, calls, *, model_first=True, incorrect_intent=False, invalid_reference=False,
                block_output=False, summary=GENERATED):
    source = AcademicService()
    source.visible = {"S001"}

    async def service(request):
        if request.url.path.endswith("/overview"):
            calls.append("academic")
        return await source(request)

    async def review(request):
        calls.append(request.direction)
        if request.direction == "output":
            if invalid_reference:
                assert "模型解读暂不可用" in request.content["text"]
            else:
                assert summary in request.content["text"]
            assert "86.25" in request.content["text"]
        blocked = block_output and request.direction == "output"
        return SemanticResult(
            verdict="risk" if blocked else "allow", reviewed_fields=request.content.keys(),
            risk_labels={"policy_violation"} if blocked else set(),
        )

    async def recognize(text, context):
        calls.append("recognize")
        assert text == QUESTION
        assert context == {"has_subject": False, "has_approved_reply": False}
        return ModelResult(
            status="matched", tasks=[Candidate(
                intent="career_advice" if incorrect_intent else "academic_review",
                fields={"student_name": "张晨"},
            )],
        )

    async def generate(question, evidence):
        calls.append("generate")
        assert question == QUESTION.replace("张晨", "该生")
        assert "班级" not in evidence[0].text and "张*" not in evidence[0].text
        assert len(evidence) == 1 and evidence[0].source == "学海"
        assert "86.25" in evidence[0].text and "S001" not in evidence[0].text
        return ReplyInterpretation(
            summary=summary, evidence_ids=["invalid" if invalid_reference else evidence[0].id],
        )

    config = settings(
        tmp_path, intent_model_first=model_first, academic_base_url="http://academic-test",
        academic_harness_token="service-token", academic_counselor_map={"preview_teacher": "academic-owner"},
    )
    return TestClient(create_app(
        config, semantic_review=review, intent_model=recognize, reply_model=generate,
        academic_transport=httpx.MockTransport(service),
    ))


def test_rule_route_skips_only_the_intent_model(tmp_path):
    calls = []
    with make_client(tmp_path, calls, model_first=False) as client:
        result = chat(client)(QUESTION, "1")
        assert result["status"] == "answered"
        assert GENERATED in result["reply"]["text"]
        assert calls == ["input", "academic", "generate", "output"]
        assert "intent_model" not in {step["step"] for step in result["processing_steps"]}


def test_longfeng_models_run_in_order_and_replay_preserves_approved_answer(tmp_path):
    calls = []
    with make_client(tmp_path, calls) as client:
        send = chat(client)
        result = send(QUESTION, "1")
        assert result["status"] == "answered"
        assert "长风解读" in result["reply"]["text"]
        assert GENERATED in result["reply"]["text"]
        assert {step["step"]: step["state"] for step in result["processing_steps"]} == {
            "input_rules": "done",
            "input_semantic": "allowed",
            "input_decision": "allowed",
            "intent_context": "done",
            "intent_rules": "done",
            "intent_model": "done",
            "intent_decision": "done",
            "dispatch": "done",
            "academic_call": "done",
            "academic_data": "done",
            "reply_assembly": "done",
            "reply_model": "done",
            "output_rules": "done",
            "output_semantic": "allowed",
            "output_decision": "allowed",
        }
        assert send(QUESTION, "1") == result
        assert calls == ["input", "recognize", "academic", "generate", "output"]


def test_models_cannot_override_known_intent_or_publish_unverified_references(tmp_path):
    calls = []
    with make_client(tmp_path, calls, incorrect_intent=True, invalid_reference=True) as client:
        result = chat(client)(QUESTION, "1")
        assert result["status"] == "answered"
        assert GENERATED not in result["reply"]["text"]
        assert "86.25" in result["reply"]["text"]
        assert calls == ["input", "recognize", "academic", "generate", "output"]


def test_summary_can_quote_values_from_authorized_evidence(tmp_path):
    summary = "样例课程平均分为 86.25，建议核对未通过的课程。"
    with make_client(tmp_path, [], summary=summary) as client:
        result = chat(client)(QUESTION, "1")
        assert result["status"] == "answered"
        assert summary in result["reply"]["text"]


def test_generated_text_waits_for_output_review(tmp_path):
    calls = []
    with make_client(tmp_path, calls, block_output=True) as client:
        headers = {"Authorization": "Bearer preview-a"}
        sid = client.post("/v1/chat/sessions", headers=headers).json()["session_id"]
        response = client.post(
            f"/v1/chat/sessions/{sid}/messages", headers=headers,
            json={"client_message_id": "1", "message": QUESTION},
        )
        result = json.loads(response.text.rsplit("data: ", 1)[-1])
        assert result["status"] == "blocked"
        assert [data["stage"] for event, data in events(response) if event == "progress"] == [
            "input_review", "recognize_intent", "query_academic", "compose_reply", "output_review",
        ]
        assert result["processing_steps"][-2:] == [
            {"step": "output_semantic", "state": "blocked"}, {"step": "output_decision", "state": "blocked"},
        ]
        assert [data["state"] for event, data in events(response)
                if event == "step" and data["step"] == "output_semantic"] == ["running", "blocked"]
        assert "event: delta" not in response.text and GENERATED not in response.text
        assert calls == ["input", "recognize", "academic", "generate", "output"]
