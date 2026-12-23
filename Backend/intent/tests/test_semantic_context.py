"""V2 short-term semantic projection and server-owned resolution of replies."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from Backend.intent.llm import TextModelRecognizer, parse_prediction
from Backend.intent.models import (
    ActiveTask,
    Candidate,
    ContextDecision,
    IntentRequest,
    IntentSnapshot,
    IntentTask,
    ModelResult,
    QueryProposal,
    QuerySpec,
)
from Backend.intent.semantic_context import model_context
from Backend.intent.service import recognize_intent

CONFIRM = "我想看看我负责的学生资料"
CHOOSE = "我想看看我负责的学生信息"


def route(text, snapshot=None, *, model=None, listed=False):
    request = IntentRequest(request_id="current", approved_message=text, session_snapshot=snapshot or IntentSnapshot(),
                            roster_context="listed" if listed else None)
    return asyncio.run(recognize_intent(request, model=model))


def waiting(text):
    result = route(text)
    return IntentSnapshot(source_turn_id="server-turn", pending_clarification=result.clarification.pending,
                          pending_tasks=[task for task in result.tasks if task.missing_fields],
                          pending_choice=result.clarification.choice, pending_choice_id="internal-choice")


@pytest.mark.parametrize("answer", ["是的", "对", "就是这个", "确认", "可以"])
def test_only_an_explicit_closed_proposal_can_be_confirmed(answer):
    model = AsyncMock()
    result = route(answer, waiting(CONFIRM), model=model)
    task, = result.tasks
    assert result.context_relation == "confirmation"
    assert task.profile_view == "roster" and not task.subject_ref and task.source_turn_id == "server-turn"
    for original in (CHOOSE, "所有学生的学号", "查他的成绩", "张晨毕业这事帮我看看"):
        repeated = route(answer, waiting(original), model=model)
        assert not repeated.tasks and repeated.clarification.repeat
    model.assert_not_awaited()


@pytest.mark.parametrize("answer,view", [
    ("第一个", "roster"), ("第二项", "student_id"), ("后者", "student_id"), ("都要", "student_id"),
    ("我想要后面那种", "student_id"), ("我只想了解之后那项", "student_id"),
    ("只看学号", "student_id"), ("不要联系方式，只要学号", "student_id"),
])
def test_choose_a_directory_view_without_unrequested_contacts(answer, view):
    result = route(answer, waiting(CHOOSE))
    task, = result.tasks
    assert task.profile_view == view and task.query.scope == "my_students"
    assert not set(task.query.requested_fields).intersection({"email", "phone"})
    assert result.context_relation in {"selection", "correction"}


def test_open_supplement_and_change_of_proposal():
    first = route("不是", waiting(CONFIRM))
    assert not first.tasks and first.context_relation == "negation"
    assert first.clarification.pending.options == ("roster", "student_id")
    assert not route("第三个", waiting(CHOOSE)).tasks
    assert route("算了，不查了", waiting(CHOOSE)).context_relation == "cancellation"
    assert route("我带的", waiting("所有学生的学号")).tasks[0].roster_scope == "own"
    assert route("张晨", waiting("查他的成绩")).context_relation == "supplement"


def test_business_options_are_bound_to_the_original_question():
    snapshot = waiting("张晨毕业这事帮我看看")
    for answer, intent, condition in (("前者", "policy_lookup", "policy_topic"),
                                      ("第二个", "academic_risk", "risk_type")):
        result = route(answer, snapshot)
        task, = result.tasks
        assert task.intent == intent and task.known_fields["student_name"] == "张晨"
        assert condition in task.known_fields and task.source_turn_id == snapshot.source_turn_id
    assert set(route("李欣悦的成绩", snapshot).tasks[0].known_fields.values()) == {"李欣悦"}


def test_choice_preserves_the_selected_period_and_metric_only_on_the_server():
    snapshot = waiting("查张晨上学期的平均分还是就业方向")
    academic, = route("第一项", snapshot).tasks
    assert academic.known_fields == {"student_name": "张晨", "time_range": "上学期"}
    assert academic.metric == "平均分"
    career, = route("第二项", snapshot).tasks
    assert career.known_fields == {"student_name": "张晨"}
    both = route("都要", snapshot).tasks
    assert [t.known_fields for t in both] == [academic.known_fields, career.known_fields]
    context = model_context(IntentRequest(request_id="turn", approved_message="问题", session_snapshot=snapshot))
    assert "张晨" not in str(context) and "上学期" not in str(context)


def test_explicit_choice_uses_only_compatible_conditions_and_never_replaces_a_new_subject():
    snapshot = waiting("查张晨上学期的平均分还是就业方向")
    for text in ("查成绩", "学业情况"):
        same, = route(text, snapshot).tasks
        assert same.metric == "平均分" and same.known_fields["time_range"] == "上学期"
    changed, = route("改查本学期绩点", snapshot).tasks
    assert changed.known_fields == {"student_name": "张晨", "time_range": "本学期"}
    assert changed.metric == "绩点"
    for text in ("换成王宇航的成绩", "说错了，是王宇航的成绩"):
        result = route(text, snapshot)
        switched, = result.tasks
        assert result.context_relation == "correction"
        assert switched.known_fields == {"student_name": "王宇航"}
        assert not switched.metric and not switched.subject_ref


def test_unbound_group_asks_for_scope_and_does_not_accept_a_bare_yes():
    snapshot = waiting("他们的学号")
    assert snapshot.pending_clarification.kind == "open"
    assert snapshot.pending_clarification.missing_fields == ("roster_scope",)
    assert not route("是的", snapshot).tasks
    assert route("我带的", snapshot).tasks[0].roster_scope == "own"


def test_switch_correction_and_negative_field_preserve_only_the_requested_operation():
    subject = "student:A"
    current = IntentSnapshot(subject_ref=subject)
    current.last_student_task = route("他的本学期平均分", current).tasks[0]
    moved = route("那王宇航呢？", current)
    assert moved.context_relation == "subject_switch" and not moved.tasks[0].subject_ref
    amended = route("电话就算了，我只想知道他上学期的平均分。", current)
    task, = amended.tasks
    assert amended.context_relation == "correction" and task.subject_ref == subject
    assert task.known_fields == {"time_range": "上学期"}
    assert task.query.requested_fields == ("average_score",) and task.query.exclusions == ("phone",)
    assert not route("不要联系方式", current).tasks


def test_verified_group_can_ground_a_number_but_never_a_different_id():
    text = "那他们对应的编号也给我一下"
    active = ActiveTask(topic="student_lookup", status="completed", query=QuerySpec(
        operation="list", scope="my_students", requested_fields=("student_name", "class_name"),
    ))
    snapshot = IntentSnapshot(active_task=active, source_turn_id="private-turn")
    client = AsyncMock()
    proposal = Candidate(intent="student_lookup", query=QueryProposal(
        operation="list", scope="previous_group", requested_fields=["student_id"], evidence=text,
    ))
    client.complete_json.return_value = ModelResult(status="matched", tasks=[proposal]).model_dump_json()
    model = TextModelRecognizer(client)
    result = route(text, snapshot, model=model, listed=True)
    assert result.context_relation == "continuation" and result.tasks[0].roster_scope == "previous"
    client.complete_json.assert_awaited_once()
    messages = client.complete_json.await_args.args[0]
    data = json.loads(messages[1]["content"])
    assert data["message"] == text and "private-turn" not in str(messages)
    view = data["context"]["semantic"]
    assert view["has_verified_previous_group"] and view["previous_fields"] == ["student_name", "class_name"]
    assert not route(text, snapshot, model=model).tasks
    assert "semantic" not in model_context(IntentRequest(request_id="test", approved_message=text, session_snapshot=snapshot))
    for bad in ["他们的档案编号呢", "他们的课程编号是什么", "把刚才那批人的学号和邮箱都发给同事"]:
        proposal.query.evidence = bad
        invalid = AsyncMock(return_value=ModelResult(status="matched", tasks=[proposal]))
        assert all(t.roster_scope is None for t in route(bad, snapshot, model=invalid, listed=True).tasks)


@pytest.mark.parametrize(("question", "pending", "retained"), [
    ("许宁一共缺过几节课", False, False),
    ("她一共缺过几节课", False, True),
    ("查询课程", True, True),
])
def test_previous_pronoun_does_not_prime_an_independent_query(question, pending, retained):
    client = AsyncMock()
    client.complete_json.return_value = '{"status":"out_of_scope"}'
    context = {"has_subject": True, "semantic": {
        "active_topic": "academic_review", "previous_scope": "current_student",
        "previous_fields": ["average_score"], "has_pending_task": pending,
    }}
    asyncio.run(TextModelRecognizer(client)(question, context))
    messages = client.complete_json.await_args.args[0]
    projected = json.loads(messages[-1]["content"])["context"]["semantic"]
    assert ("previous_scope" in projected) == retained
    assert projected["previous_fields"] == ["average_score"]
    assert context["semantic"]["previous_scope"] == "current_student"


def test_projected_context_contains_no_slot_values_and_does_not_inherit_an_in_turn_subject():
    task = IntentTask(id="sensitive-id", intent="academic_review", target="xuehai",
                      known_fields={"student_name": "张晨", "time_range": "上学期"}, missing_fields=["student_name"])
    request = IntentRequest(
        request_id="private", approved_message="新问题",
        session_snapshot=IntentSnapshot(
            subject_ref="student:secret", source_turn_id="private-source", pending_tasks=[task],
            reply_message_id="private-reply",
        ),
    )
    value = model_context(request)
    assert value["has_subject"] and value["has_approved_reply"]
    assert value["semantic"]["pending_fields"] == ["student_name"]
    assert value["semantic"]["active_topic"] == "academic_review"
    assert all(v not in str(value) for v in ("张晨", "上学期", "private", "secret", "sensitive-id"))
    assert "semantic" not in model_context(request, prior={"李欣悦"})


@pytest.mark.parametrize("text,option,evidence,allowed", [
    ("我想了解学生编号那种", "student_id", None, True),
    ("我想了解学生编号那种", "roster", None, False),
    ("我想了解学生编号那种", "student_id", "编号", False),
    ("我想了解学生编号那种", "career_advice", None, False),
    ("我只想了解全校同学的学号", "student_id", None, False),
    ("我想看学号和电话", "student_id", None, False),
])
def test_model_option_is_constrained_by_active_choices_and_evidence(text, option, evidence, allowed):
    decision = ContextDecision(relation="selection", option=option, evidence=evidence or text)
    model = AsyncMock(return_value=ModelResult(status="context", decision=decision))
    result = route(text, waiting(CHOOSE), model=model)
    model.assert_awaited_once()
    data = model.await_args.args[1]["semantic"]
    assert data["clarification_options"] == ["roster", "student_id"]
    assert data["task_status"] == "awaiting_clarification"
    assert bool(result.tasks) == allowed
    if allowed:
        assert result.path == "model" and result.tasks[0].profile_view == "student_id"
    else:
        assert result.clarification and result.clarification.repeat


def test_decision_cannot_grant_permissions_or_execute_without_a_pending_question():
    decision = {"relation": "confirmation", "evidence": "请照您说的来吧"}
    payload = {"status": "context", "decision": decision}
    for extra in ({"subject_ref": "private"}, {"option": "roster"}, {"permission": "contact.read"}):
        with pytest.raises(ValueError):
            parse_prediction(json.dumps({**payload, "decision": {**decision, **extra}}))
    model = AsyncMock(return_value=ModelResult.model_validate(payload))
    assert not route(decision["evidence"], model=model).tasks
    assert not route(decision["evidence"], waiting(CHOOSE), model=model).tasks
    assert route(decision["evidence"], waiting(CONFIRM), model=model).context_relation == "confirmation"
