"""Coverage and grounding regressions. No branch may replace an unresolved filter by a larger read."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from Backend.intent.models import (
    Candidate,
    IntentRequest,
    IntentSnapshot,
    ModelResult,
    QueryProposal,
)
from Backend.intent.service import recognize_intent


def route(text, model=None, snapshot=None, listed=False):
    request = IntentRequest(request_id="coverage", approved_message=text, session_snapshot=snapshot or IntentSnapshot(),
                            roster_context="listed" if listed else None)
    result = asyncio.run(recognize_intent(request, model=model))
    if model is not None:
        assert model.await_count <= 1
    return result


def predict(text, field, *, name=None, scope="my_students", filters=()):
    group = scope in {"my_students", "previous_group"}
    query = QueryProposal(operation="list" if group else "query", scope=scope,
                          requested_fields=field, evidence=text, filters=filters)
    intent = "student_lookup" if group or "student_id" in field else "academic_review"
    candidate = Candidate(intent=intent, fields={"student_name": name} if name else {}, query=query)
    return AsyncMock(return_value=ModelResult(status="matched", tasks=[candidate]))


@pytest.mark.parametrize("text,field", [
    ("查看许宁的绩点", "gpa"),
    ("方雨欣的课程平均成绩大概是多少", "average_score"),
    ("查看许宁的已修得的学分", "earned_credits"),
    ("许宁缺勤次数多少", "absences"),
])
def test_field_is_preserved_without_a_model(text, field):
    model = AsyncMock(side_effect=TimeoutError)
    result = route(text, model)
    assert result.rule_state == "complete"
    assert [t.query.requested_fields for t in result.tasks] == [(field,)]
    model.assert_not_awaited()


def test_weak_clue_needs_grounded_field_and_cannot_become_an_overview():
    text = "许宁的学分攒了多少"
    model = predict(text, ["earned_credits"], name="许宁", scope="named_student")
    result = route(text, model)
    model.assert_awaited_once()
    assert result.tasks[0].metric == "已获学分"
    for invalid in ("gpa", "academic_record"):
        result = route(text, predict(text, [invalid], name="许宁", scope="named_student"))
        assert not result.tasks
    assert not route(text, AsyncMock(side_effect=TimeoutError)).tasks


@pytest.mark.parametrize("text", [
    "只列出我管的学生中当过班长的那些人", "我只想看我带的学生当中担任过班干部的同学名单",
    "我所带学生里拿过助学金的有哪些", "请列出我带的学生名单，跳过大四学生",
    "我手下这些孩子只看前五名", "只给我看在社团任职的我所带学生名单",
    "我照看的同学中参加过辩论赛的请列一下", "我所带学生的名单，按照入学日期排列",
])
def test_model_cannot_drop_unrepresented_list_predicates(text):
    for filters in ((), (text,)):
        result = route(text, predict(text, ["student_name", "class_name"], filters=filters))
        assert not result.tasks and result.status != "matched"


def test_server_detects_an_omitted_previous_group_filter():
    text = "上面那些人中住在校内的学号"
    result = route(text, predict(text, ["student_id"], scope="previous_group"), listed=True)
    assert not result.tasks


def test_unattested_filter_and_literal_omission_fail_closed():
    text = "我手下同学的学号能帮忙汇总一下吗"
    for model in (predict(text, ["student_id"], filters=("本地生",)),
                  predict(text[:-2], ["student_id"])):
        assert not route(text, model).tasks


def test_two_people_inherit_only_the_shared_predicate():
    tasks = route("许宁和钱青的平均分").tasks
    assert [(t.known_fields["student_name"], t.metric) for t in tasks] == [("许宁", "平均分"), ("钱青", "平均分")]
    assert not any(t.depends_on for t in tasks)


def test_new_period_keeps_metric_but_an_explicit_domain_switch_drops_it():
    last, = route("查许宁本学期的平均分").tasks
    last.subject_ref = "student:a"
    last.known_fields.pop("student_name")
    context = IntentSnapshot(subject_ref=last.subject_ref, last_student_task=last, source_turn_id="t0")
    result = route("不是本学期，是上个学期", snapshot=context)
    task, = result.tasks
    assert result.context_relation == "correction"
    assert task.known_fields == {"time_range": "上学期"} and task.metric == "平均分"
    switched, = route("就业方面呢", snapshot=context).tasks
    assert switched.intent == "career_advice" and switched.subject_ref == last.subject_ref
    assert not switched.known_fields and not switched.metric
    assert not route("不是下学期，是上学期", snapshot=context).tasks
    assert not route("就业方面呢").tasks


def test_filters_must_not_be_lost_when_model_fails():
    text = "许宁上学期的平均分只算必修课"
    result = route(text, AsyncMock(side_effect=TimeoutError))
    assert result.rule_state == "partial" and result.clarification and not result.tasks


def test_a_partial_name_cannot_become_an_identifier_read():
    text = "劳驾核对一下许宁远的学生编号"
    assert not route(text, predict(text, ["student_id"], name="许宁", scope="named_student")).tasks


def test_two_metrics_do_not_expand_to_an_overview():
    result = route("许宁本学期的平均分和绩点")
    assert [(t.metric, t.known_fields["time_range"]) for t in result.tasks] == [
        ("平均分", "本学期"), ("绩点", "本学期")
    ]


def test_unsupported_date_window_never_becomes_latest_record():
    result = route("许宁上个月的成绩", AsyncMock(side_effect=TimeoutError))
    assert result.clarification and not result.tasks


def test_invalid_model_shape_with_uncovered_filter_still_explains_limit():
    result = route("只列出我管的学生中当过班长的那些人", AsyncMock(side_effect=ValueError))
    assert result.clarification and not result.tasks and result.issue == "unsupported"


def test_semantic_field_must_not_switch_business_on_student_id_read():
    question = "许宁登记的学生编号多少"
    result = route(question, predict(question, ["academic_record"], name="许宁", scope="named_student"))
    assert not result.tasks


def test_only_a_standalone_courtesy_can_be_omitted_from_single_id_evidence():
    core = "许宁的学号能帮忙核对一下吗"
    for surrounding, allowed in [
        ("麻烦了，{}，我核实一下", True), ("请问，{}，谢谢您", True),
        ("{}，并转发给同事", False), ("只要班长的，{}", False), ("{}，不要学号", False)
    ]:
        model = predict(core, ["student_id"], name="许宁", scope="named_student")
        result = route(surrounding.format(core), model)
        assert bool(result.tasks) == allowed


def risk(text, label="graduation", name="许宁"):
    candidate = Candidate(intent="academic_risk", fields={"student_name": name, "risk_type": label},
                          query=QueryProposal(operation="assess", scope="named_student",
                                              requested_fields=["risk"], evidence=text))
    return AsyncMock(return_value=ModelResult(status="matched", tasks=[candidate]))


@pytest.mark.parametrize("label", ["graduation", "graduation_delay"])
def test_verified_risk_category_is_not_a_literal_name_or_time(label):
    text = "许宁毕业时间会被往后拖吗"
    result = route(text, risk(text, label))
    task, = result.tasks
    assert task.known_fields == {"student_name": "许宁", "risk_type": "graduation_delay"}
    assert task.query.requested_fields == ("risk",)
    assert not route(text, risk(text, label, name="钱青")).tasks
    assert not route(text, risk(text, "retake_schedule")).tasks


@pytest.mark.parametrize("text", ["许宁想知道有关安排", "许宁如何申请延期毕业", "许宁想补办毕业证",
                                  "许宁的事情先不考虑毕业时间会往后拖吗"])
def test_category_does_not_create_a_risk_read_without_a_grounded_question(text):
    assert not route(text, risk(text)).tasks


@pytest.mark.parametrize("label", ["毕业风险", "毕业延期", "graduation_delay"])
def test_risk_category_ignores_courtesies_only(label):
    core = "许宁毕业时间会被往后拖吗"
    assert route(f"我想问下，{core}，谢谢您", risk(core, label)).tasks
    assert not route(f"只看必修课，{core}", risk(core, label)).tasks


def test_legacy_risk_category_needs_an_independent_subject():
    def legacy(name):
        candidate = Candidate(intent="academic_risk", fields={"student_name": name, "risk_type": "graduation"})
        return AsyncMock(return_value=ModelResult(status="matched", tasks=[candidate]))
    text = "许宁毕业时间会被往后拖吗"
    assert route(text, legacy("许宁")).tasks
    assert not route(text, legacy("钱青")).tasks
    assert not route("许宁的事情，另外想问毕业时间会被往后拖吗", legacy("许宁")).tasks


def test_candidate_may_not_implicitly_include_a_preposition_in_a_name():
    question = "许宁按目前进度毕业时间会被往后拖吗"
    assert not route(question, risk(question, name="许宁按")).tasks
