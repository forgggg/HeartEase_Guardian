"""V2 candidate -> verified query -> existing execution view."""
import asyncio
import json
from typing import get_args
from unittest.mock import AsyncMock

import pytest

from Backend.intent.contracts import describe_task
from Backend.intent.diagnostics import Failure, observe_failures
from Backend.intent.llm import parse_prediction, prediction_schema
from Backend.intent.models import (
    CONVERSATION_INTENTS,
    BusinessIntent,
    Candidate,
    IntentRequest,
    IntentSnapshot,
    IntentTask,
    ModelResult,
    QueryProposal,
    QuerySpec,
)
from Backend.intent.registry import REGISTRY
from Backend.intent.service import recognize_intent


def run(text, *candidates, listed=False, subject=None):
    request = IntentRequest(
        request_id="v2", approved_message=text, roster_context="listed" if listed else None,
        session_snapshot=IntentSnapshot(subject_ref=subject),
    )
    model = AsyncMock(return_value=ModelResult(status="matched", tasks=list(candidates)) if candidates else None)
    result = asyncio.run(recognize_intent(request, model=model))
    assert model.await_count == int(bool(candidates))
    return result


def directory(text, fields=("student_id",), scope="my_students", **kw):
    return Candidate(intent="student_lookup", query=QueryProposal(
        operation="list", scope=scope, requested_fields=fields, evidence=text, **kw,
    ))


def test_registry_describes_every_existing_business_view_and_no_conversation_reads():
    assert set(REGISTRY) == set(get_args(BusinessIntent)) | CONVERSATION_INTENTS
    for intent, spec in REGISTRY.items():
        assert bool(spec.reads) == (intent not in CONVERSATION_INTENTS)
        for read in spec.reads:
            for scope in read.scopes:
                query = QuerySpec(operation=read.operation, scope=scope, requested_fields=read.outputs)
                assert spec.resolve(query) is read
                if not read.model_allowed:
                    with pytest.raises(ValueError):
                        spec.resolve(query, from_model=True)
    schema = prediction_schema(1)["properties"]["tasks"]["items"]["properties"]["query"]
    assert set(schema["required"]) == {"operation", "scope", "requested_fields", "evidence"}
    fields = set(schema["properties"]["requested_fields"]["items"]["enum"])
    assert {"class_name", "student_id", "student_name"} <= fields
    assert fields.isdisjoint({"phone", "email", "profile", "subject_ref"})
    assert not schema["additionalProperties"]


@pytest.mark.parametrize("override", [
    {"requested_fields": []}, {"requested_fields": ["student_id", "student_id"]},
    {"requested_fields": ["token"]}, {"exclusions": ["student_id"]},
    {"scope": "all_students"}, {"operation": "export"}, {"evidence": "  "},
    {"student_ids": ["S001"]}, {"permissions": ["contact.read"]}, {"subject_ref": "pc:S001"},
])
def test_model_cannot_inject_authority_values_or_conflicting_projections(override):
    query = directory("我所带班级").query.model_dump() | override
    with pytest.raises(ValueError):
        parse_prediction(json.dumps({"intent": "student_lookup", "query": query}))


def test_compatibility_and_nonbusiness_isolation():
    legacy = IntentTask.model_validate({"id": "t1", "intent": "academic_review", "target": "xuehai"})
    assert legacy.query is None and describe_task(legacy).scope == "unspecified"
    assert parse_prediction('{"intent":"academic_review"}').tasks[0].query is None
    for intent in [*CONVERSATION_INTENTS, "session_summary", "history_lookup", "context_synthesis"]:
        with pytest.raises(ValueError):
            Candidate(intent=intent, query=directory("学生").query)
    for q in ("你好", "我之前都问了哪些问题"):
        assert run(q).tasks[0].query is None


@pytest.mark.parametrize("rule,unseen,fields", [
    ("我都带哪些学生", "我手底下这批孩子都有谁", ("student_name", "class_name")),
    ("给我我所带学生的学号", "我手下这些同学的学号能帮忙汇总一下吗", ("student_id",)),
])
def test_rule_and_structured_model_produce_identical_authorized_tasks(rule, unseen, fields):
    known = run(rule, subject="unrelated")
    parsed = run(unseen, directory(unseen, fields), subject="unrelated")
    assert known.path == "rules" and parsed.path == "model"
    task, = parsed.tasks
    assert known.tasks == parsed.tasks
    assert task.query == QuerySpec(operation="list", scope="my_students", requested_fields=fields)
    assert task.data_requirements == ["authorized_roster"] and task.subject_ref is None
    assert unseen not in task.model_dump_json() and "evidence" not in task.model_dump()


@pytest.mark.parametrize("exclusions", [(), ("email",), ("phone", "email")])
def test_backend_enforces_explicit_exclusions_even_when_model_omits_them(exclusions):
    text = "我管的同学只想看学号，不要手机和邮箱"
    task, = run(text, directory(text, exclusions=exclusions)).tasks
    assert task.query.exclusions == ("phone", "email")
    assert task.profile_view == "student_id" and task.roster_scope == "own"


@pytest.mark.parametrize("text,fields", [
    ("请汇总我手下同学的学号，不要学号", ("student_id",)),
    ("请汇总我手下同学的学号和手机", ("student_id",)),
    ("请汇总我手下同学的学号", ("student_name", "class_name")),
    ("我手底下这批孩子都有谁", ("student_id",)),
    ("请汇总其他辅导员带班学生的学号", ("student_id",)),
    ("我现在想看看所有学生的学号", ("student_id",)),
    ("给我这所学校的学生学号", ("student_id",)),
    ("请汇总我手下男生的学号", ("student_id",)),
    ("请汇总我负责的女生名单", ("student_name", "class_name")),
    ("请汇总我手下同学的学号", ("phone",)),
    ("请汇总我手下同学的学号", ("student_id", "class_name")),
])
def test_reject_projection_that_changes_scope_fields_or_action(text, fields):
    result = run(text, directory(text, fields))
    assert not result.tasks


def test_known_task_and_unsupported_actions_retain_priority():
    text = "我负责的学生里谁挂科了"
    result = run(text, directory(text, ("student_name", "class_name")))
    task, = result.tasks
    assert task.intent == "academic_review" and task.missing_fields == ["student_name"]
    assert not task.profile_view and not task.roster_scope
    assert run("请把我管的同学的学号发给同事").status == "out_of_scope"


def test_grounding_cannot_replace_source_or_pretend_there_is_an_exclusion():
    text = "烦请核实我名下学生的学号"
    for candidate in (
        directory("我名下学生的学号"), directory(text, exclusions=("phone",)),
        directory(text).model_copy(update={"fields": {"student_name": "学生"}}),
        directory(text).model_copy(update={"depends_on": [0]}),
        Candidate(intent="student_lookup"),
    ):
        with observe_failures() as failures:
            assert not run(text, candidate).tasks
            assert failures


def test_previous_group_is_server_bound_and_never_expands_to_own_roster():
    text = "把刚才那批人的学号给我列一列"
    proposal = directory(text, scope="previous_group")
    missing = run(text, proposal, subject="previous-person")
    assert missing.status == "clarify_intent" and missing.clarification.missing_fields == ["roster_scope"]
    task, = run(text, proposal, listed=True, subject="previous-person").tasks
    assert task.query.scope == "previous_group" and task.roster_scope == "previous"
    assert not task.subject_ref and not run(text, directory(text), listed=True).tasks


@pytest.mark.parametrize("name,scope", [("张晨", "named_student"), ("他", "current_student")])
def test_single_student_id_never_falls_back_to_a_roster_or_full_profile(name, scope):
    text = name + "的学号能帮忙核对一下吗"
    proposal = Candidate(intent="student_lookup", fields={"student_name": name} if name != "他" else {},
                         query=QueryProposal(operation="query", scope=scope,
                                             requested_fields=["student_id"], evidence=text))
    task, = run(text, proposal, subject="verified").tasks
    assert task.profile_view == "student_id" and not task.roster_scope
    assert task.query.scope == scope and task.data_requirements == ["student_identity"]
    assert task.subject_ref == ("verified" if name == "他" else None)


def test_projection_in_multiple_clauses_cannot_overwrite_independent_tasks():
    part = "我手下这些同学的学号能帮忙汇总一下吗"
    result = run(part + "？再给张晨一些就业建议", directory(part))
    assert [task.intent for task in result.tasks] == ["career_advice"]
    assert result.unrecognized_parts == 1


def test_metric_has_to_be_in_the_correct_clause_and_is_bound_to_existing_executor():
    text = "张晨各科均分大致处于什么水平"
    candidate = Candidate(intent="academic_review", fields={"student_name": "张晨"}, query=QueryProposal(
        operation="query", scope="named_student", requested_fields=["average_score"], evidence=text,
    ))
    task, = run(text, candidate).tasks
    assert task.metric == "平均分" and task.query.requested_fields == ("average_score",)
    candidate.query.requested_fields = ("gpa",)
    with observe_failures() as failures:
        result = run(text, candidate)
        assert Failure.FIELD in failures
        assert all(task.metric != "绩点" for task in result.tasks)


@pytest.mark.parametrize("question,fields", [
    ("张晨是哪个班的", ("class_name",)), ("张晨学的什么专业", ("major",)),
    ("张晨的班级和专业", ("class_name", "major")),
])
def test_basic_student_query_is_limited_to_requested_fields(question, fields):
    task, = run(question).tasks
    assert task.query.requested_fields == fields


def test_independent_projections_are_grounded_in_their_own_clauses():
    first, second = "查张晨的班级", "查李欣悦的专业"
    candidates = [Candidate(
        intent="student_lookup", source_part=i, fields={"student_name": name},
        query=QueryProposal(operation="query", scope="named_student", requested_fields=[field], evidence=part),
    ) for i, (part, name, field) in enumerate([(first, "张晨", "class_name"), (second, "李欣悦", "major")])]
    result = run(first + "，再" + second, *candidates)
    assert [task.query.requested_fields for task in result.tasks] == [("class_name",), ("major",)]
    candidates[0].query.evidence = second
    result = run(first + "，再" + second, *candidates)
    assert result.unrecognized_parts == 1 and len(result.tasks) == 1
    assert result.tasks[0].known_fields == {"student_name": "李欣悦"}


@pytest.mark.parametrize("question,field", [("他是哪个班的", "class_name"), ("他的学号", "student_id")])
def test_pending_projection_rebinds_the_subject_without_expanding_fields(question, field):
    pending = run(question)
    assert pending.clarification and pending.tasks[0].query.scope == "unspecified"
    request = IntentRequest(request_id="resume", approved_message="张晨",
                            session_snapshot=IntentSnapshot(pending_tasks=pending.tasks))
    task, = asyncio.run(recognize_intent(request)).tasks
    assert task.query.scope == "named_student" and task.query.requested_fields == (field,)
    if field == "student_id":
        assert task.data_requirements == ["student_identity"]
