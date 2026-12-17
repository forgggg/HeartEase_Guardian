import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from Backend.changfeng.reply_model import Evidence, ReplyInterpretation, TextReplyModel, interpret


@pytest.mark.parametrize("summary", [
    "岗位匹配度为97.67%。", "岗位匹配度97.67 %。", "匹配分数为97.67％。",
    "本学期表现良好。", "学业成绩优秀。", "学分28已达标。", "学分已修满。",
    "这些岗位正在招聘。", "可以直接投递。", "暂无在招岗位。",
])
def test_interpretation_rejects_changed_units_or_unjustified_judgments(summary):
    model = AsyncMock(return_value=ReplyInterpretation(summary=summary, evidence_ids=["t1", "t2"]))
    evidence = [
        Evidence("t1", "学海", "已获学分28，对应应获学分28。"),
        Evidence("t2", "鹏程", "快照岗位，匹配度97.67。"),
    ]
    assert asyncio.run(interpret(model, "请看学业和岗位", evidence, "id")) is None


def test_interpretation_accepts_verifiable_semester_values():
    summary = "本学期记录已获学分28，对应应获学分28，考勤待核实。"
    model = AsyncMock(return_value=ReplyInterpretation(summary=summary, evidence_ids=["t1"]))
    evidence = [Evidence("t1", "学海", "已获学分28，对应应获学分28。考勤数据未提供。")]
    assert asyncio.run(interpret(model, "查看学分", evidence, "id")) == summary


def test_selection_preserves_missing_data_and_joins_in_request_order():
    client = AsyncMock()
    client.complete_json.return_value = '{"t2":"建议整理Java项目。","t1":[2,1]}'
    facts = ("样例课程平均分 86.1。", "绩点 3.57。", "考勤数据未提供。")
    evidence = [
        Evidence("t1", "学海", "本学期\n" + "\n".join(facts), facts),
        Evidence("t2", "鹏程", "技能 Java"),
    ]
    text = asyncio.run(interpret(TextReplyModel(client), "查学业和就业", evidence, "id"))
    assert text == "绩点 3.57，课程平均分 86.1，考勤数据未提供。\n建议整理Java项目。"
    prompt = json.loads(client.complete_json.call_args.args[0][1]["content"])
    assert prompt["evidence"][0]["choices"]["2"] == facts[1]
    assert "text" not in prompt["evidence"][0]
    schema = client.complete_json.call_args.kwargs["ollama_schema"]
    assert schema["required"] == ["t1", "t2"]
    assert schema["properties"]["t1"]["items"]["enum"] == [1, 2, 3]
    assert schema["properties"]["t2"]["type"] == "string"


@pytest.mark.parametrize("response", [
    '{"t1":[1]}', '{"t1":[1],"t2":"建议","t3":"额外资料"}', '{"t1":[1],"t1":[1],"t2":"建议"}',
    '{"t1":"无缺考","t2":"建议"}', '{"t1":[true],"t2":"建议"}', '{"t1":[1,1],"t2":"建议"}',
    '{"t1":[0],"t2":"建议"}', '{"t1":[2],"t2":"建议"}', '{"t1":[],"t2":"建议"}',
    '{"t1":[1],"t2":"匹配28个岗位。"}', '{"t1":[1],"t2":" "}', '[]',
])
def test_invalid_selection_or_number_from_another_source_reverts_to_facts(response):
    client = AsyncMock()
    client.complete_json.return_value = response
    evidence = [
        Evidence("t1", "学海", "本学期\n已获学分28。", ("已获学分28。",)),
        Evidence("t2", "鹏程", "技能 Java"),
    ]
    assert asyncio.run(interpret(TextReplyModel(client), "查学业和就业", evidence, "id")) is None


def test_career_focus_selects_only_supplied_skill_or_verification():
    item = Evidence("t1", "鹏程", "Java 开发\n技能 Java、SQL", ("Java", "SQL", "核对岗位要求"), "Java 开发")
    assert "SQL" in item.render([2]) and "Java 开发" in item.render([2])
    assert "核对" in item.render([3])
    for answer in ([True], [4], [1, 2], "其他岗位"):
        with pytest.raises(ValueError):
            item.render(answer)
    with pytest.raises(ValueError):
        Evidence("t1", "鹏程", "技能 Java", item.choices, "虚构岗位").render([1])
    with pytest.raises(ValueError):
        Evidence("t1", "鹏程", "Java 开发", item.choices, "Java 开发").render([2])


def test_joint_summary_must_cover_all_requested_sources():
    model = AsyncMock(return_value=ReplyInterpretation(summary="绩点 3.57。", evidence_ids=["t1"]))
    evidence = [Evidence("t1", "学海", "绩点 3.57。"), Evidence("t2", "鹏程", "模拟岗位。")]
    assert asyncio.run(interpret(model, "查学业与就业", evidence, "id")) is None
    model.assert_awaited_once()
    model.reset_mock()
    oversized = [evidence[0], Evidence("t2", "鹏程", "模拟岗位。" * 2000)]
    assert asyncio.run(interpret(model, "查学业与就业", oversized, "id")) is None
    model.assert_not_awaited()
