import asyncio

import pytest

from Backend.intent.models import Candidate, IntentRequest, IntentSnapshot, ModelResult
from Backend.intent.service import recognize_intent


def recognize(message, *, snapshot=None, hint=None, model=None):
    return asyncio.run(recognize_intent(IntentRequest(
        request_id="test", approved_message=message,
        session_snapshot=snapshot or IntentSnapshot(), template_hint=hint,
    ), model=model))


@pytest.mark.parametrize(("message", "intent", "target"), [
    ("查询张晨的基本信息", "student_lookup", "data_engine"),
    ("查询张晨同学适用的毕业要求", "policy_lookup", "wendian"),
    ("张晨本学期的学业情况怎么样？", "academic_review", "xuehai"),
    ("张晨的学业预警是怎么触发的？", "warning_lookup", "fenghuo"),
    ("张晨会不会延毕？", "academic_risk", "fenghuo"),
    ("对于张晨，有什么就业建议？", "career_advice", "pengcheng"),
    ("有哪些往届就业案例适合张晨参考？", "career_advice", "pengcheng"),
    ("先不查延毕了，给张晨就业建议", "career_advice", "pengcheng"),
])
def test_name_is_enough_and_text_controls_intent(message, intent, target):
    async def unexpected_model(*args):
        pytest.fail("清楚的规则问句无需调用模型")

    result = recognize(message, hint="todo", model=unexpected_model)
    task, = result.tasks
    assert (result.path, task.intent, task.target) == ("rules", intent, target)
    assert task.known_fields["student_name"] == "张晨"
    assert task.subject_ref is None
    assert task.missing_fields == []
    assert set(task.data_requirements) >= {"student_identity", "student_profile"}


@pytest.mark.parametrize(("message", "name"), [
    ("李欣悦本科还差多少才能结束学业？", "李欣悦"),
    ("张晨离毕业还差多少学分？", "张晨"),
    ("李欣悦同学还差几门课才能毕业？", "李欣悦"),
])
def test_graduation_gap_uses_rules_without_semantic_model(message, name):
    async def unavailable_model(*_):
        pytest.fail("明确的毕业差距查询无需调用模型")

    result = recognize(message, model=unavailable_model)
    task, = result.tasks
    assert result.path == "rules"
    assert (task.intent, task.target) == ("academic_review", "xuehai")
    assert task.known_fields == {"student_name": name, "academic_focus": "graduation_gap"}
    assert not task.missing_fields
    assert set(task.data_requirements) >= {"academic_records", "applicable_policy"}


def test_resume_only_name_and_reuse_explicit_conversation_subject():
    first = recognize("这位同学会不会延毕？")
    assert first.clarification.missing_fields == ["student_name"]
    assert first.clarification.question == "请问是哪位同学？提供姓名即可。"
    resumed = recognize("张晨", snapshot=IntentSnapshot(pending_tasks=first.tasks))
    task, = resumed.tasks
    assert resumed.path == "session"
    assert task.resume_task_id == first.tasks[0].id
    assert task.changed_fields == ["student_name"]
    assert task.known_fields["student_name"] == "张晨"
    assert not task.missing_fields

    snapshot = IntentSnapshot(subject_ref="authorized-a", last_student_task=task)
    assert recognize("他有没有学业预警？", snapshot=snapshot).tasks[0].subject_ref == "authorized-a"
    changed = recognize("刚才说错了，是李欣悦", snapshot=snapshot).tasks[0]
    assert changed.known_fields["student_name"] == "李欣悦"
    assert changed.subject_ref is None
    assert changed.intent == "academic_risk"


def test_tasks_share_policy_only_when_same_student():
    result = recognize("先查张晨的毕业要求，再看看他会不会延毕")
    policy, risk = result.tasks
    assert risk.known_fields["student_name"] == policy.known_fields["student_name"] == "张晨"
    assert risk.depends_on == [policy.id]
    assert "applicable_policy" not in risk.data_requirements

    result = recognize("先查张晨的毕业要求，然后李欣悦会不会延毕？")
    policy, risk = result.tasks
    assert risk.known_fields["student_name"] == "李欣悦"
    assert risk.depends_on == []
    assert "applicable_policy" in risk.data_requirements


def test_independent_task_can_start_and_policy_scope_changes():
    result = recognize("查一下毕业要求，也给张晨一些就业建议")
    policy, career = result.tasks
    assert result.clarification.task_ids == [policy.id]
    assert policy.missing_fields == ["policy_scope"]
    assert not career.depends_on and not career.missing_fields
    result = recognize("2023级计科专业", snapshot=IntentSnapshot(pending_tasks=[policy]))
    assert result.tasks[0].known_fields["enroll_year"] == "2023"
    assert result.clarification is None
    result = recognize(
        "刚才说错了，我是问2024级计科专业的毕业要求",
        snapshot=IntentSnapshot(last_policy=result.tasks[0]),
    )
    assert result.tasks[0].known_fields["enroll_year"] == "2024"
    assert result.tasks[0].changed_fields == ["enroll_year"]


def test_intent_ambiguity_keeps_explicit_name_and_uses_fixed_question():
    result = recognize("张晨毕业这事帮我看看")
    assert result.status == "clarify_intent"
    assert not result.tasks
    assert result.clarification.choice.student_name == "张晨"
    resumed = recognize("查毕业要求", snapshot=IntentSnapshot(pending_choice=result.clarification.choice))
    assert resumed.tasks[0].known_fields["student_name"] == "张晨"
    assert resumed.clarification is None


def test_todo_and_rewrite_use_only_injected_context():
    todo = recognize("我今天还有哪些预警待复核？").tasks[0]
    assert todo.known_fields == {"time_range": "今天", "todo_status": "待复核", "todo_type": "预警"}
    assert todo.data_requirements == ["counselor_todos"]

    reply = IntentSnapshot(reply_message_id="approved-message")
    rewrite = recognize("把上条建议整理成一段能发给学生的话", snapshot=reply).tasks[0]
    assert rewrite.known_fields == {"reply_message_id": "approved-message"}
    ambiguous = recognize("把第一条回复改成能发给学生的话", snapshot=reply).tasks[0]
    assert ambiguous.missing_fields == ["reply_reference"]


def test_semantic_fallback_receives_only_approved_text_and_availability_flags():
    async def model(message, context):
        assert message == "李欣悦本科进度走到哪一步了"
        assert context == {"has_subject": True, "has_approved_reply": False}
        return ModelResult(status="matched", tasks=[
            Candidate(intent="academic_review", fields={"student_name": "李欣悦"}),
        ])

    result = recognize("李欣悦本科进度走到哪一步了？", model=model,
                       snapshot=IntentSnapshot(subject_ref="never-send-this-ref"))
    assert result.path == "model"
    assert result.tasks[0].known_fields == {"student_name": "李欣悦"}
    assert result.tasks[0].subject_ref is None


@pytest.mark.parametrize("candidate", [
    {"intent": "unsupported_tool"},
    {"intent": "career_advice", "target": "other"},
    {"intent": "career_advice", "fields": {"student_name": "未出现的姓名"}},
    {"intent": "career_advice", "fields": {"reply_message_id": "李欣悦"}},
    {"intent": "academic_risk", "depends_on": [0]},
    {"intent": "academic_risk", "depends_on": [True]},
])
def test_invalid_model_results_never_produce_business_tasks(candidate):
    async def model(*_):
        return {"status": "matched", "tasks": [candidate]}

    result = recognize("李欣悦本科进度走到哪一步了？", model=model)
    assert result.status == "unavailable"
    assert result.tasks == []


def test_model_failure_does_not_discard_independent_rule_result():
    async def model(*_):
        raise TimeoutError

    result = recognize("给张晨一些就业建议；再说说李欣悦本科进度走到哪一步了", model=model)
    assert result.path == "rules_and_model"
    assert [task.intent for task in result.tasks] == ["career_advice"]
    assert result.unrecognized_parts == 1
    assert recognize("帮我订张机票", model=model).status == "out_of_scope"


@pytest.mark.parametrize(("message", "name", "targets"), [
    ("请结合王宇航的技能，给他一些求职建议。", "王宇航", ["pengcheng"]),
    ("郭文博想找工作，能给他一些建议吗？", "郭文博", ["pengcheng"]),
    ("罗景行有哪些岗位可选？如果没有匹配岗位，给他一些求职建议。", "罗景行", ["pengcheng"]),
    ("帮我看看赵子轩的学分和绩点，以及适合他的招聘岗位。", "赵子轩", ["xuehai", "pengcheng"]),
    ("黄佳怡的学业情况怎么样？再帮她找找合适的岗位。", "黄佳怡", ["xuehai", "pengcheng"]),
    ("吴梦瑶本学期的学业情况如何？有哪些往届就业案例可供她参考？", "吴梦瑶", ["xuehai", "pengcheng"]),
    ("郭文博同学本学期的绩点是多少？再帮他看看哪些岗位合适。", "郭文博", ["xuehai", "pengcheng"]),
    ("马诗涵目前的学业情况如何？请给她一些就业建议。", "马诗涵", ["xuehai", "pengcheng"]),
    ("张晨本学期学业怎么样？再给他一些就业建议", "张晨", ["xuehai", "pengcheng"]),
    ("先看林岚的成绩，再查我的待办，再帮她找岗位。", "林岚", ["xuehai", "data_engine", "pengcheng"]),
    ("看一下刘可的成绩，适合往哪个就业方向发展？", "刘可", ["xuehai", "pengcheng"]),
])
def test_current_student_crosses_clauses_without_reusing_old_session(message, name, targets):
    result = recognize(message, snapshot=IntentSnapshot(subject_ref="student:old"))
    assert [task.target for task in result.tasks] == targets
    assert not result.clarification and not result.unrecognized_parts
    for task in result.tasks:
        assert task.subject_ref is None
        if task.intent != "todo_lookup":
            assert task.known_fields["student_name"] == name


def test_explicit_students_and_ambiguous_references_are_separate():
    snapshot = IntentSnapshot(subject_ref="student:old")
    result = recognize("先查张晨的成绩，再给李欣悦就业建议，再帮她看看绩点", snapshot=snapshot)
    first, second, third = result.tasks
    assert [t.known_fields["student_name"] for t in (first, second)] == ["张晨", "李欣悦"]
    assert result.clarification.task_ids == [third.id]
    assert third.subject_ref is None
    pair = recognize("查一下张晨和李欣悦的成绩，再给他就业建议", snapshot=snapshot)
    assert [t.known_fields.get("student_name") for t in pair.tasks] == ["张晨", "李欣悦", None]
    assert pair.tasks[-1].missing_fields == ["student_name"]
    other = recognize("查张晨的成绩，再给另一位同学就业建议", snapshot=snapshot)
    assert other.tasks[-1].missing_fields == ["student_name"]
    assert recognize("帮她找合适的岗位", snapshot=snapshot).tasks[0].subject_ref == "student:old"
    assert recognize("帮她找合适的岗位").clarification.missing_fields == ["student_name"]


def test_dedup_respects_period_scope_and_student():
    result = recognize("杨雨桐同学这学期的绩点是多少？学分修够了吗？")
    task, = result.tasks
    assert task.known_fields == {"student_name": "杨雨桐", "time_range": "本学期"}
    assert result.clarification is None
    result = recognize("张晨本学期的成绩？上学期的成绩呢？李欣悦本学期的成绩呢？")
    assert [(t.known_fields["student_name"], t.known_fields["time_range"]) for t in result.tasks] == [
        ("张晨", "本学期"), ("张晨", "上学期"), ("李欣悦", "本学期")
    ]
    separate = recognize("张晨的成绩？张晨离毕业还差多少学分？")
    assert len(separate.tasks) == 2
    assert separate.tasks[-1].known_fields["academic_focus"] == "graduation_gap"


def test_duplicate_model_reads_are_coalesced():
    async def model(*_):
        query = Candidate(intent="academic_review", fields={"student_name": "张晨"})
        return ModelResult(status="matched", tasks=[query, query])

    result = recognize("张晨最近的学习表现咋样了？", model=model)
    assert len(result.tasks) == 1
    assert result.tasks[0].known_fields == {"student_name": "张晨"}


@pytest.mark.parametrize("question,focus", [
    ("张晨的综合学业风险如何？", "combined"),
    ("张晨重修能赶上毕业审核吗？", "retake_schedule"),
    ("张晨的必修学分还差多少？", "required_gap"),
    ("张晨上学期有哪些必修课没过？", "required_failures"),
    ("张晨有没有连续挂科？", "failure_streak"),
    ("张晨的成绩有下降趋势吗？", "score_trend"),
])
def test_fenghuo_focus_is_bound_to_the_named_student(question, focus):
    result = recognize(question)
    task, = result.tasks
    assert (result.path, task.intent, task.target) == ("rules", "academic_risk", "fenghuo")
    assert task.known_fields["risk_type"] == focus and task.known_fields["student_name"] == "张晨"


def test_single_grade_lookup_does_not_infer_a_risk_request():
    task, = recognize("张晨有挂科吗？").tasks
    assert task.intent == "academic_review" and task.target == "xuehai"
