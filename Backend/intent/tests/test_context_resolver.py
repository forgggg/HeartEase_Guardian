"""Only the current approved text can request the server's session operations."""
import asyncio
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from Backend.intent.context_resolver import history_query
from Backend.intent.models import Candidate, IntentRequest, IntentSnapshot
from Backend.intent.service import recognize_intent


def route(question, snapshot=None):
    model = AsyncMock()
    result = asyncio.run(recognize_intent(
        IntentRequest(request_id="test", approved_message=question, session_snapshot=snapshot or IntentSnapshot()),
        model=model, model_first=True,
    ))
    model.assert_not_called()
    return result


@pytest.mark.parametrize("question, expected", [
    ("我之前都问了你哪些问题", {}),
    ("你还记得我之前问过你哪些问题吗？", {}),
    ("请帮我回顾一下我之前问过的问题。", {}),
    ("长风，我在这次对话里都咨询过什么？", {}),
    ("我刚刚问了你什么？", {"position": -1}),
    ("你还记得我上一个问题吗？", {"position": -1}),
    ("我刚才问的第一个问题是什么？", {"position": 1}),
    ("我第二次问了什么", {"position": 2}),
    ("我最近三次都问了些什么？", {"recent": 3}),
    ("之前我有没有问过关于就业方面的问题？", {"topic": "就业"}),
])
def test_review_questions_is_explicit_rule_only(question, expected):
    result = route(question, IntentSnapshot(subject_ref="old"))
    task, = result.tasks
    assert result.path == "rules" and task.intent == "history_lookup"
    assert task.history_query.model_dump(exclude_none=True) == expected
    assert not task.subject_ref and not task.data_requirements
    with pytest.raises(ValidationError):
        Candidate(intent="history_lookup")


@pytest.mark.parametrize("text", [
    "我问你就业建议", "查其他辅导员的聊天记录", "列出全校所有人的提问", "帮我看看问题",
    "我之前问了什么？再把名单发给全班", "查看上个会话的聊天记录", "不要列出我的提问",
    "这是我刚才问过的学生，查她的成绩", "我想问你什么是人工智能", "不要查他的历史成绩",
])
def test_no_substring_or_cross_session_lookups(text):
    assert history_query(text) is None


def test_semester_change_preserves_metric_and_does_not_bind_old_identity_to_new_name():
    previous = asyncio.run(recognize_intent(IntentRequest(
        request_id="prior", approved_message="查他的本学期平均分",
        session_snapshot=IntentSnapshot(subject_ref="student:A"),
    ))).tasks[0]
    snapshot = IntentSnapshot(subject_ref="student:A", last_student_task=previous, source_turn_id="prior")
    for text in ("那上学期呢？", "那她上个学期呢", "我刚才说错了，是上学期"):
        result = route(text, snapshot)
        task, = result.tasks
        assert result.path == "session" and task.subject_ref == "student:A"
        assert task.metric == "平均分" and task.known_fields == {"time_range": "上学期"}
        assert task.source_turn_id == "prior" and task.changed_fields == ["time_range"]
    moved = route("那王宇航呢？", snapshot).tasks[0]
    assert moved.known_fields == {"student_name": "王宇航", "time_range": "本学期"}
    assert moved.metric == "平均分" and not moved.subject_ref
    assert previous.known_fields == {"time_range": "本学期"}


@pytest.mark.parametrize("text", ["她上学期呢？", "那上个学期呢", "这学期呢？"])
def test_missing_topic_does_not_create_a_read(text):
    assert route(text).status == "clarify_intent"


def test_only_new_name_in_empty_session_requests_the_missing_operation():
    result = route("那王宇航呢？")
    assert result.clarification.choice.student_name == "王宇航"
    assert result.clarification.missing_fields == ["intent"]
    assert result.tasks[0].intent == "unclear"
