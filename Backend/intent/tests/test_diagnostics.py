"""Fail closed on bad candidates. Never expose rejected field values or cross requests."""
import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from Backend.campus_queries import named_read
from Backend.intent.diagnostics import observe_failures
from Backend.intent.llm import TextModelRecognizer
from Backend.intent.models import IntentRequest, IntentSnapshot
from Backend.intent.service import recognize_intent
from Backend.performance import measure_turn


def recognize(question, model):
    return recognize_intent(IntentRequest(
        request_id="diag", approved_message=question,
        session_snapshot=IntentSnapshot(subject_ref="earlier", reply_message_id="approved"),
    ), model=model)


@pytest.mark.parametrize("error,expected", [
    (TimeoutError("private"), "timeout"),
    (httpx.ConnectError("private"), "transport"),
    (json.JSONDecodeError("private", "answer", 0), "invalid_json"),
    (ValueError("private"), "contract"),
    (RuntimeError("private"), "model_error"),
])
def test_unavailable_errors_do_not_invent_tasks_or_leak_text(error, expected):
    model = AsyncMock(side_effect=error)
    with observe_failures() as seen, measure_turn("failure") as metrics:
        result = asyncio.run(recognize("周明远最近适合往哪个行业发展？", model))
    assert not result.tasks and result.status == "unavailable"
    assert [v.value for v in seen] == [expected]
    assert metrics.intent["failure_kind"] == expected
    assert "private" not in str(metrics.intent) and "周明远" not in str(metrics.intent)
    model.assert_awaited_once()


@pytest.mark.parametrize("task,reason", [
    (dict(intent="career_advice", fields={"student_name": "王小明"}), "field_source"),
    (dict(intent="career_advice", fields={"student_name": "周明"}), "subject_conflict"),
    (dict(intent="career_advice", source_part=2), "source_part"),
    (dict(intent="career_advice", depends_on=[0]), "dependency"),
    (dict(intent="unknown"), "contract"),
])
def test_rejected_candidate_has_stable_reason(task, reason):
    with observe_failures() as seen:
        result = asyncio.run(recognize("周明远最近适合往哪个行业发展？", AsyncMock(
            return_value={"status": "matched", "tasks": [task]},
        )))
    assert not result.tasks and result.status == "unavailable"
    assert [v.value for v in seen] == [reason]


def test_concurrent_observation_is_scoped_to_one_call():
    async def once(error):
        with observe_failures() as seen:
            await asyncio.sleep(0)
            await recognize("周明远最近适合往哪个行业发展？", AsyncMock(side_effect=error))
            return [v.value for v in seen]

    async def run():
        return await asyncio.gather(once(TimeoutError()), once(ValueError()))

    assert asyncio.run(run()) == [["timeout"], ["contract"]]


def test_qualified_joint_request_requires_both_domains_without_dependencies():
    client = AsyncMock()
    client.complete_json.return_value = '{"intent":"career_advice"}'
    question = "何晓彤的绩点足以证明她能达到岗位要求吗？"
    with observe_failures() as seen:
        result = asyncio.run(recognize(question, TextModelRecognizer(client)))
    assert result.status == "unavailable" and not result.tasks
    assert [f.value for f in seen] == ["domain_conflict"]
    client.complete_json.assert_awaited_once()
    args = client.complete_json.await_args
    assert "分别列 academic_review 和 career_advice" in args.args[0][0]["content"]
    task = args.kwargs["ollama_schema"]["properties"]["tasks"]["items"]
    assert "depends_on" not in task["properties"]


def test_period_synonym_is_limited_to_the_current_clause():
    model = AsyncMock(return_value=dict(status="matched", tasks=[
        dict(intent="academic_review", fields={"time_range": "本学期"}),
    ]))
    task, = asyncio.run(recognize("孙雅楠这一学期各门课考得如何？", model)).tasks
    assert task.known_fields == {"student_name": "孙雅楠", "time_range": "本学期"}
    bad = asyncio.run(recognize("孙雅楠上学期各门课考得如何？", model))
    assert bad.status == "unavailable" and not bad.tasks


@pytest.mark.parametrize("question,domains", [
    ("孙雅楠这学期的课修得怎样，有什么工作机会适合她？", ["academic_review", "career_advice"]),
    ("先聊孙雅楠的求职计划，再聊她的课程表现。", ["career_advice", "academic_review"]),
    ("孙雅楠的绩点和能投的公司分别怎么样？请说明理由。", ["academic_review", "career_advice"]),
    ("孙雅楠能申请哪些岗位，附学业与招聘信息的更新时间。", ["career_advice", "academic_review"]),
    ("我要和孙雅楠面谈，请分别整理她的绩点和就业建议。", ["academic_review", "career_advice"]),
    ("请结合孙雅楠的成绩给她就业建议。", ["career_advice"]),
    ("孙雅楠找工作可以投什么岗位，再给两点行动建议。", ["career_advice"]),
])
def test_same_person_and_presentation_do_not_create_phantom_tasks(question, domains):
    model = AsyncMock(side_effect=TimeoutError())
    result = asyncio.run(recognize(question, model))
    model.assert_not_awaited()
    assert [t.intent for t in result.tasks] == domains
    assert all(t.known_fields["student_name"] == "孙雅楠" and not t.subject_ref for t in result.tasks)
    assert not result.unrecognized_parts and not result.clarification


def test_recruitment_period_does_not_overwrite_an_academic_read():
    result = asyncio.run(recognize("胡睿哲的上学期学分和这学期能投的企业分别是什么？", None))
    academic, career = result.tasks
    assert academic.known_fields == {"student_name": "胡睿哲", "time_range": "上学期"}
    assert career.known_fields == {"student_name": "胡睿哲"}


def test_career_words_do_not_identify_a_student():
    assert named_read("能投的岗位") is None
    result = asyncio.run(recognize("孙雅楠的成绩和能投的岗位", None))
    assert [t.known_fields["student_name"] for t in result.tasks] == ["孙雅楠", "孙雅楠"]


def test_formatting_never_discards_a_new_student_or_a_cancelled_action():
    result = asyncio.run(recognize("孙雅楠的绩点。请说明理由。再聊王宇航的就业建议。", None))
    assert [t.known_fields["student_name"] for t in result.tasks] == ["孙雅楠", "王宇航"]
    result = asyncio.run(recognize("张晨的成绩，不要再聊她的就业建议。", None))
    assert [t.intent for t in result.tasks] == ["academic_review"]


@pytest.mark.parametrize("question", [
    "请给高宇航写一段谈话开场，讲清学分以及可以考虑的公司。用三句话。",
    "帮我向高宇航解释，他还有没过的课吗？求职先选什么方向？把事实和建议分开。",
    "高宇航的绩点、应聘条件分别有哪些证据？还缺什么？",
    "高宇航这学期到课情况如何，能不能按照这个判断他适合哪个岗位？",
])
def test_presentation_is_not_a_third_task(question):
    model = AsyncMock(side_effect=TimeoutError())
    result = asyncio.run(recognize(question, model))
    model.assert_not_awaited()
    assert [task.intent for task in result.tasks] == ["academic_review", "career_advice"]
    assert not result.clarification and not result.unrecognized_parts
    assert all(t.known_fields["student_name"] == "高宇航" and not t.subject_ref for t in result.tasks)


@pytest.mark.parametrize("question,domain", [
    ("上面提过的这名同学本学期到课情况如何？", "academic_review"),
    ("能帮我看看他能去什么样的公司吗？", "career_advice"),
])
def test_prior_subject_prefixes_do_not_invent_names(question, domain):
    task, = asyncio.run(recognize(question, None)).tasks
    assert task.intent == domain and task.subject_ref == "earlier"
    assert "student_name" not in task.known_fields


def test_single_meeting_subject_and_time_owned_by_server():
    client = AsyncMock()
    question = "我要跟吴明远聊聊，请从上学期学业和就业两个角度给出建议。"
    client.complete_json.return_value = json.dumps({"status": "matched", "tasks": [
        {"intent": "academic_review"}, {"intent": "career_advice"},
    ]})
    result = asyncio.run(recognize(question, TextModelRecognizer(client)))
    schema = client.complete_json.await_args.kwargs["ollama_schema"]
    tasks = schema["properties"]["tasks"]
    assert tasks["minItems"] == tasks["maxItems"] == 2
    fields = tasks["items"]["properties"]["fields"]["properties"]
    assert set(fields) == {"student_name", "time_range"}
    assert fields["student_name"]["enum"] == ["吴明远"]
    assert fields["time_range"]["enum"] == ["上学期"]
    academic, career = result.tasks
    assert academic.known_fields == {"student_name": "吴明远", "time_range": "上学期"}
    assert career.known_fields == {"student_name": "吴明远"}
    client.complete_json.assert_awaited_once()


def test_no_single_subject_inference_for_two_names_or_invalid_candidates():
    from Backend.intent.llm import _server_owns_fields
    from Backend.intent.rules import stated_name

    assert not stated_name("从本学期的学业情况来看")
    assert not _server_owns_fields("吴明远的绩点和孙悦的就业建议")
    assert not _server_owns_fields("吴明远上学期和本学期的成绩如何")
    for q, fields in [("吴明远的绩点能否证明孙悦能达到岗位要求吗？", {}),
                      ("吴明远的成绩能证明他能达到岗位要求吗？", {"student_name": "吴明"})]:
        client = AsyncMock()
        client.complete_json.return_value = json.dumps({"status": "matched", "tasks": [
            {"intent": "academic_review"}, {"intent": "career_advice", "fields": fields},
        ]})
        result = asyncio.run(recognize(q, TextModelRecognizer(client)))
        assert result.status == "unavailable" and not result.tasks


def test_known_single_domain_does_not_require_generated_student_fields():
    client = AsyncMock()
    client.complete_json.return_value = '{"intent":"career_advice"}'
    result = asyncio.run(recognize("吴明远的简历与这个岗位合不合适？", TextModelRecognizer(client)))
    schema = client.complete_json.await_args.kwargs["ollama_schema"]
    assert "fields" not in schema["properties"]["tasks"]["items"]["properties"]
    assert "student_name" not in schema["properties"]
    task, = result.tasks
    assert task.intent == "career_advice" and task.known_fields == {"student_name": "吴明远"}
