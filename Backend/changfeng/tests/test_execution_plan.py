"""Check the second authorization boundary independently of inference and prompts."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from Backend.changfeng.harness import (
    Harness,
    RecordBatch,
    StudentBranch,
    TaskExecution,
    execute_bound,
    prepare_execution,
)
from Backend.changfeng.turn import run_intent_turn
from Backend.common.identity import Principal
from Backend.common.models import SendMessage, SessionState, TurnContext
from Backend.intent.models import IntentRequest, IntentTask
from Backend.intent.service import recognize_intent


def plan_for(text):
    return asyncio.run(recognize_intent(IntentRequest(request_id="test", approved_message=text))).tasks


def test_waiting_dependency_blocks_only_its_branch():
    policy, risk = plan_for("先查张晨的毕业要求，再看看他会不会延毕")
    policy.missing_fields = ["policy_topic"]
    career, = plan_for("李欣悦的就业方向")
    career.id = "next"
    plan = prepare_execution([policy, risk, career], None)
    assert plan.runnable == (career,)
    assert plan.waiting == {policy.id, risk.id}


def test_conflicting_names_permissions_and_query_descriptions_fail_before_execution():
    policy, risk = plan_for("先查张晨的毕业要求，再看看他会不会延毕")
    risk.known_fields["student_name"] = "李欣悦"
    with pytest.raises(PermissionError):
        prepare_execution([policy, risk], None)
    principal = Principal("test", "测试", "模拟", "counselor", 1, frozenset({"S001"}))
    task = IntentTask(id="t1", intent="academic_review", target="xuehai", subject_ref="student:S002")
    with pytest.raises(PermissionError):
        prepare_execution([task], principal)
    task.subject_ref = "student:S001"
    task.known_fields["student_name"] = "张晨"
    with pytest.raises(PermissionError):
        prepare_execution([task], principal)
    task, = plan_for("张晨本学期的平均分")
    task.query.scope = "my_students"
    with pytest.raises(PermissionError):
        prepare_execution([task], principal)


def test_changed_binding_fails_closed_and_timeout_is_local():
    task = IntentTask(id="t1", intent="academic_review", target="xuehai", subject_ref="student:S001")
    service = AsyncMock()
    service.name = "academic"
    service.execute.return_value = TaskExecution("t1", "academic", (StudentBranch("xh:S002", "answered"),))
    with pytest.raises(PermissionError):
        asyncio.run(execute_bound(service, task, "owner", "r"))
    service.execute.side_effect = TimeoutError
    assert asyncio.run(execute_bound(service, task, "owner", "r")).resolution == "unavailable"
    service.execute.side_effect = PermissionError
    with pytest.raises(PermissionError):
        asyncio.run(execute_bound(service, task, "owner", "r"))


def test_previous_group_is_never_replaced_by_the_current_directory():
    service = AsyncMock()
    harness = Harness(None, service)
    service.visible_refs.return_value = {"pc:S001", "pc:S002"}
    for ids in (set(), {"S001"}):
        with pytest.raises(PermissionError):
            asyncio.run(harness.bound_roster("owner", "r", ids))
    service.roster_refs.assert_not_awaited()


def test_record_and_academic_reads_start_independently_and_keep_successful_result():
    async def attempt():
        academic_started = asyncio.Event()
        records_started = asyncio.Event()

        async def records(task, owner, request_id):
            records_started.set()
            await academic_started.wait()
            return RecordBatch(owner, task.id, "模拟待办已核实")

        async def overview(task, owner, request_id):
            academic_started.set()
            await records_started.wait()
            raise TimeoutError

        service = AsyncMock()
        service.name = "academic"
        service.execute.side_effect = overview
        harness = Harness(service, None, record_reader=records)
        msg = SendMessage(client_message_id="test", message="查今天的待办；查张晨的成绩")
        context = TurnContext("teacher", "r", "s", 0, SessionState(), [])
        async with asyncio.timeout(2):
            result = await run_intent_turn(msg, context, harness=harness)
        assert result.status == "partial" and "模拟待办已核实" in result.reply.text
        assert not result.protected_subject_refs
        service.execute.assert_awaited_once()

    asyncio.run(attempt())
