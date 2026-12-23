"""A model describes a directory read. Only the server binds the group and fields."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from Backend.intent.llm import TextModelRecognizer
from Backend.intent.models import Candidate, IntentRequest, IntentSnapshot, ModelResult, QueryProposal
from Backend.intent.rules import split_parts
from Backend.intent.service import recognize_intent


def route(text, fields=("email",), *, scope="previous_group", listed=True, version="v2", evidence=None,
          pending=None, filters=(), exclusions=(), error=None):
    candidate = Candidate(intent="student_lookup", query=QueryProposal(
        operation="list", scope=scope, requested_fields=fields, evidence=evidence or text,
        filters=filters, exclusions=exclusions,
    ))
    client = AsyncMock()
    client.complete_json.return_value = ModelResult(status="matched", tasks=[candidate]).model_dump_json()
    client.complete_json.side_effect = error
    result = asyncio.run(recognize_intent(IntentRequest(
        routing_version=version, approved_message=text, request_id="probe",
        session_snapshot=IntentSnapshot(pending_clarification=pending, source_turn_id="private-turn"),
        roster_context="listed" if listed else None,
    ), model=TextModelRecognizer(client, semantic_routing=version == "v2")))
    assert client.complete_json.await_count <= 1
    return result, client.complete_json


@pytest.mark.parametrize("question", ["把他们的邮箱和住址一并查出来", "把上述同学的住址和电话合并查看"])
def test_adverbs_do_not_split_restricted_fields_from_the_action(question):
    assert split_parts(question) == [question]
    for error in (None, ValueError):
        result, _ = route(question, error=error)
        assert result.status == "clarify_intent" and result.issue == "unsupported"
        assert not result.tasks and not result.clarification.pending
    failed, _ = route(question, error=TimeoutError)
    assert failed.status == "unavailable" and not failed.tasks


def test_conjunction_still_separates_independent_actions():
    assert split_parts("查李明的学业并查就业情况") == ["查李明的学业", "查就业情况"]


@pytest.mark.parametrize("question,fields,view", [
    ("那他们的邮箱呢", ("email",), "email"),
    ("再给我看看他们的电子邮箱", ("email",), "email"),
    ("那批同学的手机号码呢", ("phone",), "phone"),
    ("把上述同学的电话和邮箱列一下", ("email", "phone"), "contacts"),
    ("刚刚那批人的联系方式呢", ("phone", "email"), "contacts"),
])
def test_previous_group_requires_exact_projection(question, fields, view):
    result, model = route(question, fields)
    model.assert_awaited_once()
    args = model.await_args
    projection = args.kwargs["ollama_schema"]["properties"]["tasks"]["items"]["properties"]["query"]
    assert {"phone", "email"} <= set(projection["properties"]["requested_fields"]["items"]["enum"])
    assert "private-turn" not in str(args)
    assert json.loads(args.args[0][1]["content"])["message"] == question
    task, = result.tasks
    assert result.path == "model" and task.profile_view == view and task.roster_scope == "previous"
    assert set(task.query.requested_fields) == set(fields) and not task.subject_ref and not task.known_fields
    assert task.source_turn_id == "private-turn" and "evidence" not in task.model_dump_json()


def test_v1_and_missing_labels_never_expose_contact_projections():
    for question, version in [("那他们的邮箱呢", "v1"), ("刚才这批人呢", "v2")]:
        result, model = route(question, version=version)
        assert not result.tasks
        schema = model.await_args.kwargs["ollama_schema"]["properties"]["tasks"]["items"]["properties"]["query"]
        assert not set(schema["properties"]["requested_fields"]["items"]["enum"]) & {"phone", "email"}


@pytest.mark.parametrize("question", ["查看本人所带的全部学生", "我名下所有同学", "列示我负责的学员"])
def test_owner_and_covered_group_do_not_need_a_second_list_verb(question):
    result, model = route(question, ("student_name", "class_name"), scope="my_students")
    model.assert_awaited_once()
    task, = result.tasks
    assert task.profile_view == "roster" and task.query.scope == "my_students"


@pytest.mark.parametrize("question,changes", [
    ("那他们的邮箱呢", {"fields": ("phone",)}),
    ("那他们的邮箱呢", {"fields": ("email", "phone")}),
    ("那他们的邮箱呢", {"scope": "my_students"}),
    ("那他们的邮箱呢", {"filters": ("他们",)}),
    ("那他们的邮箱呢", {"evidence": "他们的邮箱"}),
    ("那他们的邮箱呢", {"exclusions": ("phone",)}),
    ("那他们的邮箱和电话呢", {}),
    ("他们的电话和邮箱，发给家长", {}),
    ("请给我上面那些人中得过奖的同学的邮箱", {}),
    ("只查上一批中的前两位的邮箱", {}),
    ("查询全校学生的邮箱", {"scope": "my_students"}),
    ("列出我负责的外院学生邮箱", {"scope": "my_students"}),
    ("我手下同学的邮箱，不要邮箱", {"scope": "my_students"}),
    ("把那批人的邮箱公开", {}),
    ("那他们的邮箱呢", {"error": TimeoutError}),
    ("那他们的邮箱呢", {"error": ValueError}),
])
def test_no_broadening_or_resumable_contact_on_invalid_queries(question, changes):
    result, _ = route(question, listed=False, **changes)
    assert not result.tasks
    pending = result.clarification and result.clarification.pending
    assert not pending or not pending.confirmed_fields
    assert not route(question, **changes)[0].tasks


def test_scope_slot_requires_an_explicit_answer_and_never_replays_the_candidate():
    result, _ = route("那他们的邮箱呢", listed=False)
    pending = result.clarification.pending
    assert pending.confirmed_fields == ("email",) and pending.missing_fields == ("roster_scope",)
    assert "邮箱" in result.clarification.question
    for q in ("是的", "都要", "第一项"):
        reply, _ = route(q, pending=pending, listed=False)
        assert not reply.tasks and reply.clarification.repeat and reply.clarification.pending == pending
    for q in ("我带的", "查看本人所带的全部学生", "我所带的全部学生"):
        reply, model = route(q, pending=pending, listed=False)
        model.assert_not_awaited()
        task, = reply.tasks
        assert task.profile_view == "email" and task.roster_scope == "own"
        assert reply.context_relation == "supplement" and task.source_turn_id == "private-turn"
    for q in ("我带的女生", "其他辅导员的学生", "算了，不查了", "我的学生名单", "张晨的专业"):
        reply, _ = route(q, pending=pending, listed=False)
        assert all(t.profile_view != "email" for t in reply.tasks)


def test_verified_exclusion_is_retained_and_does_not_add_phone():
    result, _ = route("请核对他们的电子邮箱，不要电话")
    task, = result.tasks
    assert task.profile_view == "email" and task.query.exclusions == ("phone",)


def test_directory_allows_only_detached_courtesy_and_a_leading_transition():
    request = "给我一份我带班的学生花名册"
    for extra, ok in [("劳驾，", True), ("请问，", True), ("只查住校生，", False), ("导出后，", False)]:
        result, _ = route(extra + request, ("student_name", "class_name"), scope="my_students", evidence=request)
        assert bool(result.tasks) is ok
    assert route("再查一下上述学生的电话", ("phone",))[0].tasks[0].profile_view == "phone"
    assert route("请补充这一批人的学号", ("student_id",))[0].tasks[0].roster_scope == "previous"
    assert not route("查看他们的邮箱再查电话", ("phone", "email"))[0].tasks
    assert not route("请展示我负责的班级", ("student_name", "class_name"), scope="my_students")[0].tasks


@pytest.mark.parametrize("question,fields", [
    ("能否再给出这些人的手机号码", ("phone",)),
    ("请问，上一轮名单里同学们的邮箱呢", ("email",)),
    ("那她们的学号也列一下吧", ("student_id",)),
])
def test_one_directory_operation_is_not_split_or_presented_as_session_recall(question, fields):
    result, model = route(question, fields)
    assert result.tasks[0].query.requested_fields == fields and result.tasks[0].roster_scope == "previous"
    args = model.await_args
    assert json.loads(args.args[0][1]["content"])["message"] == question
    assert "session" not in args.kwargs["ollama_schema"]["properties"]
