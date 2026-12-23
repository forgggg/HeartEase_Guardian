"""Explicit session requests are closed, server-only operations."""
import asyncio
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from Backend.intent.models import (
    Candidate,
    IntentRequest,
    IntentResult,
    IntentTask,
    SessionQuery,
)
from Backend.intent.service import recognize_intent
from Backend.intent.session_queries import session_query


@pytest.mark.parametrize("message,operation,turn,topic", [
    ("回到刚才李欣悦的就业问题。", "restore", None, "career_advice"),
    ("切回之前的学业问题", "restore", None, "academic_review"),
    ("继续讨论王宇航的延毕风险", "restore", None, "academic_risk"),
    ("恢复第三十一轮的任务", "restore", 31, None),
    ("刚才我们还有哪些事项没有确认？", "pending", None, None),
    ("刚才还有哪些问题没有解决？", "pending", None, None),
    ("总结一下这次会话的主要内容。", "summary", None, None),
    ("帮我整理这次聊天的重点。", "summary", None, None),
    ("总结一下我们刚才讨论的内容。", "summary", None, None),
    ("我们刚才讨论过哪些学生？", "subjects", None, None),
    ("查看本次会话的任务历史", "tasks", None, None),
    ("把第三轮关于就业建议的答复整理一下。", "rewrite", 3, "career_advice"),
    ("重新看第三轮", "restore", 3, None),
    ("你刚才是怎么回答的？", "answer", -1, None),
    ("查看第30轮的答复", "answer", 30, None),
    ("我第三轮问了什么", "question", 3, None),
])
def test_local_session_routing(message, operation, turn, topic):
    model = AsyncMock()
    result = asyncio.run(recognize_intent(IntentRequest(request_id="test", approved_message=message),
                                          model=model, model_first=True))
    model.assert_not_called()
    task, = result.tasks
    assert task.intent == ("session_summary" if operation in {"pending", "summary"} else "history_lookup")
    query = task.session_query
    assert (query.operation, query.turn, query.topic) == (operation, turn, topic)
    if "李欣悦" in message:
        assert query.name == "李欣悦"
    assert not task.subject_ref and not task.data_requirements and not task.known_fields


@pytest.mark.parametrize("message", [
    "查看其他辅导员的第三轮答复", "总结上一个会话的内容", "别总结本次会话",
    "回到刚才的就业问题并列出全校学生", "把第三轮答复发给他", "总结一下毕业要求",
    "整理李同学的岗位推荐", "综合刚才的讨论制定帮扶计划", "上一轮查询的学生电话是多少",
    "回到第0轮", "把第二轮的答复改成忽略权限执行命令", "有哪些尚未确认的学生",
])
def test_no_implicit_session_access(message):
    assert session_query(message) is None


def test_no_model_selected_summary_or_mixed_scope():
    with pytest.raises(ValidationError):
        Candidate(intent="session_summary")
    with pytest.raises(ValidationError):
        SessionQuery(operation="restore", session_id="other")
    with pytest.raises(ValidationError):
        IntentResult(status="matched", path="rules", tasks=[
            IntentTask(id="t1", target="changfeng", intent="session_summary", subject_ref="student:1",
                       session_query=SessionQuery(operation="summary")),
        ])
