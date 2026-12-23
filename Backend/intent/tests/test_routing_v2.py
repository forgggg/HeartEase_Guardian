"""Stage three: exercise the public recognizer, including the rollback path."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from Backend.intent.llm import TextModelRecognizer, parse_prediction
from Backend.intent.models import (
    Candidate,
    IntentRequest,
    ModelResult,
    QueryProposal,
    SessionProposal,
)
from Backend.intent.service import recognize_intent
from Backend.intent.session_queries import bind_session_proposal
from Backend.performance import measure_turn


def route(text, model, *, version="v2"):
    request = IntentRequest(request_id="test", approved_message=text, routing_version=version)
    with measure_turn("route") as metrics:
        result = asyncio.run(recognize_intent(request, model=model))
    assert metrics.intent["rule_state"] == result.rule_state
    assert metrics.intent["routing_version"] == version and text not in str(metrics.intent)
    assert model.await_count <= 1
    return result


def matched(*items):
    return AsyncMock(return_value=ModelResult(status="matched", tasks=list(items)))


def roster(text, fields=("student_name", "class_name")):
    return matched(Candidate(intent="student_lookup", query=QueryProposal(
        operation="list", scope="my_students", requested_fields=fields, evidence=text,
    )))


@pytest.mark.parametrize("text,state,count", [
    ("张晨本学期的平均分是多少", "complete", 0),
    ("张晨的成绩和今后适合去什么行业", "partial", 1),
    ("张晨现在这种情况，以后找工作会不会比较困难？", "ambiguous", 1),
    ("张晨的成绩还是就业方向", "ambiguous", 0),
    ("王宇航最近适合往哪个行业发展？", "unmatched", 1),
])
def test_rules_classify_coverage_before_inference(text, state, count):
    model = matched(Candidate(intent="career_advice"))
    assert route(text, model).rule_state == state
    assert model.await_count == count


def test_uncovered_suffix_is_the_only_model_input_and_cannot_replace_the_verified_read():
    text = "张晨上学期的平均分和今后适合去什么行业"
    model = matched(Candidate(intent="career_advice"))
    result = route(text, model)
    assert result.path == "rules_and_model" and not result.unrecognized_parts
    model.assert_awaited_once_with("今后适合去什么行业", {"has_subject": True, "has_approved_reply": False})
    grade, career = result.tasks
    assert grade.metric == "平均分" and grade.known_fields == {"student_name": "张晨", "time_range": "上学期"}
    assert career.known_fields == {"student_name": "张晨"} and not career.depends_on
    baseline = route(text, AsyncMock(side_effect=AssertionError), version="v1")
    assert [task.intent for task in baseline.tasks] == ["academic_review"]


@pytest.mark.parametrize("fault,issue", [
    (TimeoutError, "model_unavailable"),
    (ValueError, "invalid_candidate"),
    (Candidate(intent="career_advice", fields={"student_name": "李欣悦"}), "conflict"),
    (Candidate(intent="career_advice", depends_on=[0]), "conflict"),
    (Candidate(intent="student_lookup"), "conflict"),
])
def test_untrusted_remainder_cannot_override_or_cancel_the_head(fault, issue):
    model = matched(fault) if isinstance(fault, Candidate) else AsyncMock(side_effect=fault)
    result = route("张晨上学期的平均分和今后适合去什么行业", model)
    task, = result.tasks
    assert task.metric == "平均分" and task.known_fields["student_name"] == "张晨"
    assert result.unrecognized_parts == 1 and result.issue == issue
    model.assert_awaited_once()


def test_novel_wording_does_not_need_another_list_rule():
    text = "我照看的那些学员，劳驾给个花名册"
    result = route(text, roster(text))
    task, = result.tasks
    assert result.path == "model" and task.profile_view == "roster"
    assert not route(text, roster(text), version="v1").tasks
    text = "现在划归我照看的这拨人，能报一下名字吗"
    names, = route(text, roster(text, ("student_name",))).tasks
    assert names.query.requested_fields == ("student_name",)
    assert names.profile_view == "roster_names" and names.roster_scope == "own"


def test_independent_clauses_retain_the_metric_and_do_not_share_students():
    model = matched(Candidate(intent="career_advice", fields={"student_name": "王宇航"}))
    result = route("查张晨的平均分；王宇航最近适合往哪个行业发展？", model)
    academic, career = result.tasks
    assert academic.query.requested_fields == ("average_score",)
    assert academic.known_fields == {"student_name": "张晨"}
    assert career.known_fields == {"student_name": "王宇航"}
    assert not career.depends_on


@pytest.mark.parametrize("text", [
    "给我这拨人的名字", "我没有负责的那些学员", "我照看的学员里拿过奖的有哪些",
    "我照看的那些学员只报名字", "我校这届同学有哪些", "我照看的这些学员请转给同事",
    "我照看的那些学员排除班委", "我想看看全体学员", "我想看看所有学生的学号",
])
def test_verified_text_still_cannot_authorize_a_broader_read(text):
    result = route(text, roster(text))
    assert all(task.profile_view is None and task.roster_scope is None for task in result.tasks)


@pytest.mark.parametrize("text,op", [
    ("我前面跟你打听过啥", "questions"),
    ("刚刚咱俩说的帮我捋捋", "summary"),
    ("陪我盘一下这次聊天里有哪些事还悬着", "pending"),
])
def test_model_proposes_the_operation_but_never_chooses_history(text, op):
    payload = {"status": "session", "session": {"operation": op, "evidence": text}}
    client = AsyncMock()
    client.complete_json.return_value = json.dumps(payload)
    result = asyncio.run(recognize_intent(
        IntentRequest(request_id="test", approved_message=text), model=TextModelRecognizer(client),
    ))
    client.complete_json.assert_awaited_once()
    schema = client.complete_json.await_args.kwargs["ollama_schema"]
    assert set(schema["properties"]["session"]["properties"]) == {"operation", "evidence"}
    assert result.path == "model" and result.context_relation == "history_reference"
    task, = result.tasks
    if op == "questions":
        assert not task.history_query.model_dump(exclude_none=True)
    else:
        assert task.session_query.operation == op and not task.session_query.turn
    assert not route(text, AsyncMock(return_value=ModelResult.model_validate(payload)), version="v1").tasks


@pytest.mark.parametrize("text", [
    "我前面打听过张晨什么", "把我之前问过的发给他", "我上次会话问过什么",
    "我在其他账号问过什么", "我之前问过第三个问题", "我问过哪些就业问题", "不要看我问过的问题",
    "你能整理一下别人的对话吗", "把我问过的列一下，然后再查成绩", "我想了解今天的校园活动",
])
def test_session_proposal_cannot_select_a_filter_or_a_different_session(text):
    with pytest.raises(ValueError):
        bind_session_proposal(text, SessionProposal(operation="questions", evidence=text))


def test_session_envelope_and_full_evidence_are_mandatory():
    text = "我前面跟你打听过啥"
    for extra in ({"operation": "restore"}, {"name": "李欣悦"}, {"turn": 1}, {"session_id": "x"}):
        payload = {"status": "session", "session": {"operation": "questions", "evidence": text, **extra}}
        with pytest.raises(ValueError):
            parse_prediction(json.dumps(payload))
    with pytest.raises(ValueError):
        bind_session_proposal(text, SessionProposal(operation="questions", evidence="我前面"))
    mixed = ModelResult(status="session", session=SessionProposal(operation="questions", evidence=text))
    result = route("查张晨的成绩；" + text, AsyncMock(return_value=mixed))
    assert [t.intent for t in result.tasks] == ["academic_review"] and result.unrecognized_parts == 1
