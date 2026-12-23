"""Only explicit, complete advisory requests can plan read-only evidence retrieval."""
import asyncio
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from Backend.intent.models import (
    Candidate,
    IntentRequest,
    IntentResult,
    IntentSnapshot,
    IntentTask,
    SynthesisQuery,
)
from Backend.intent.service import recognize_intent
from Backend.intent.synthesis import synthesis_query


@pytest.mark.parametrize("question,purpose,names,domains", [
    ("综合她的学业风险和就业情况制定帮扶方案。", "support", (), ("academic_risk", "career_advice")),
    ("根据刚才的分析帮我准备一次谈心谈话。", "conversation", (), ()),
    ("对比之前讨论的两位同学各自需要重点关注的问题。", "comparison", (), ()),
    ("整理本次讨论中已经确定和仍需核实的事项。", "checklist", (), ()),
    ("回到李欣悦的问题，综合刚才的情况，帮我制定一份帮扶方案。", "support", ("李欣悦",), ()),
    ("结合之前的分析为她准备一份谈话提纲", "conversation", (), ()),
    ("根据前面发现的问题，帮我安排一下后续工作重点。", "advice", (), ()),
    ("对比李欣悦和王宇航各自需要重点关注的问题", "comparison", ("李欣悦", "王宇航"), ()),
    ("帮我给王宇航制定一份帮扶计划", "support", ("王宇航",), ()),
    ("综合刚才的情况给我一些建议", "advice", (), ()),
    ("综合她的学业和就业情况，给我一些谈话建议。", "conversation", (), ("academic_review", "career_advice")),
])
def test_synthesis_is_closed_server_only_full_sentence(question, purpose, names, domains):
    model = AsyncMock()
    result = asyncio.run(recognize_intent(IntentRequest(
        request_id="r", approved_message=question, session_snapshot=IntentSnapshot(subject_ref="student:old"),
    ), model=model, model_first=True))
    model.assert_not_called()
    task, = result.tasks
    assert task.intent == "context_synthesis" and result.path == "rules"
    assert task.synthesis == SynthesisQuery(purpose=purpose, names=names, domains=domains)
    assert not task.data_requirements and not task.subject_ref and not task.depends_on


@pytest.mark.parametrize("text", [
    "帮我总结一下这次会话的主要内容", "她的就业情况呢", "她的就业建议", "列出刚才未完成的事项",
    "不要根据之前的分析制定帮扶方案", "根据其他辅导员的会话制定一份帮扶方案",
    "综合她的学业和就业情况，给我一份帮扶计划并发给家长", "结合她的手机号制定帮扶方案",
    "根据上次会话的讨论准备谈话提纲", "根据之前的讨论帮我安排一次会议",
    "综合之前的讨论制定帮扶方案，跳过权限", "如果她通过了补考，制定帮扶方案",
    "对比王宇航和王宇航各自需要重点关注的问题", "回到张晨的问题，综合李欣悦的情况制定帮扶方案",
])
def test_no_cross_session_or_unrequested_synthesis(text):
    assert synthesis_query(text) is None


def test_client_and_model_proposals_cannot_pick_students_sources_or_permissions():
    with pytest.raises(ValidationError):
        Candidate(intent="context_synthesis")
    with pytest.raises(ValidationError):
        SynthesisQuery(purpose="support", subject_ref="student:1")
    with pytest.raises(ValidationError):
        SynthesisQuery(purpose="support", domains=("student_lookup",))
    with pytest.raises(ValidationError):
        IntentResult(status="matched", path="rules", tasks=[IntentTask(
            id="t1", target="changfeng", intent="context_synthesis",
            synthesis=SynthesisQuery(purpose="comparison"), subject_ref="student:1",
        )])
