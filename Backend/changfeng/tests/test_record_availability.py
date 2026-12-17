"""Unavailable record services must not produce demo evidence on any public channel."""
import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from Backend.changfeng.harness import RecordBatch
from Backend.changfeng.main import create_app
from Backend.changfeng.tests.test_chat import OWNER, create_session, events, settings
from Backend.changfeng.tests.test_harness import AcademicService
from Backend.changfeng.tests.test_intent_preview import allow_review


@pytest.mark.parametrize(("text", "intent"), [
    ("张晨本学期是否收到学业警告？", "warning_lookup"),
    ("李欣悦有没有学业预警？", "warning_lookup"),
    ("今天还有哪些待办？", "todo_lookup"),
    ("这周尚未办理的事项有多少？", "todo_lookup"),
])
@pytest.mark.parametrize("fault", ["disabled", "timeout", "network", "missing"])
def test_unavailable_record_has_no_answer_or_replay_leak(tmp_path, text, intent, fault):
    reader = None if fault == "disabled" else AsyncMock(return_value=None)
    if fault == "timeout":
        reader.side_effect = TimeoutError
    if fault == "network":
        reader.side_effect = httpx.ReadTimeout("private diagnostic")
    review = AsyncMock(side_effect=allow_review)
    with TestClient(create_app(settings(tmp_path, intent_preview=True),
                               semantic_review=review, record_reader=reader)) as client:
        path = create_session(client)
        body = {"message": text, "client_message_id": "once"}
        for replay in (False, True):
            frames = events(client.post(path, headers=OWNER, json=body))
            assert frames[0][1]["replayed"] is replay
            assert not any(e == "delta" for e, _ in frames)
            assert "private diagnostic" not in str(frames)
            done = frames[-1][1]
            assert done["status"] == "unavailable" and done["notice"]
            assert not any(done.get(k) for k in ("reply", "citations", "text", "missing_fields"))
        history, = client.get(path, headers=OWNER).json()["items"]
        assert history["status"] == "unavailable"
        assert not any(history.get(k) for k in ("message", "reply", "text", "citations"))
    if reader:
        reader.assert_awaited_once()
        task, owner, _ = reader.await_args.args
        assert task.intent == intent and owner == "teacher_a"
    assert all(call.args[0].direction == "input" for call in review.await_args_list)


@pytest.mark.parametrize("text", ["李欣悦有没有学业预警？", "我今天有哪些待办？"])
def test_bad_record_scope_is_denied(tmp_path, text):
    async def wrong_owner(task, actor, request_id):
        return RecordBatch("teacher_b", task.id, "不可见的事项")

    with TestClient(create_app(settings(tmp_path, intent_preview=True), semantic_review=allow_review,
                               record_reader=wrong_owner)) as client:
        frames = events(client.post(create_session(client), headers=OWNER,
                                    json={"message": text, "client_message_id": "request"}))
        assert frames[-1][1]["status"] == "denied"
        assert "不可见的事项" not in str(frames)
        assert not any(e == "delta" for e, _ in frames)


def test_warning_query_without_student_requires_clarification(tmp_path):
    reader = AsyncMock()
    with TestClient(create_app(settings(tmp_path, intent_preview=True), semantic_review=allow_review,
                               record_reader=reader)) as client:
        frames = events(client.post(create_session(client), headers=OWNER,
                                    json={"message": "他有没有学业预警？", "client_message_id": "request"}))
        assert frames[-1][1]["status"] == "needs_info"
        reader.assert_not_awaited()



def test_record_timeout_cancels_stalled_reader(tmp_path):
    cancelled = []

    async def stalled(task, actor, request_id):
        try:
            await asyncio.sleep(1)
        finally:
            cancelled.append(task.intent)

    config = settings(tmp_path, intent_preview=True, record_timeout_seconds=0.01)
    with TestClient(create_app(config, semantic_review=allow_review, record_reader=stalled)) as client:
        frames = events(client.post(create_session(client), headers=OWNER,
                                    json={"message": "今天有哪些待办？", "client_message_id": "wait"}))
        assert frames[-1][1]["status"] == "unavailable"
        assert cancelled == ["todo_lookup"]
        assert not any(event == "delta" for event, _ in frames)


@pytest.mark.parametrize("refs", [(), ("pc:S001",), ("xh:other",), ("xh:S001",)])
def test_warning_requires_visible_subject_including_replay(tmp_path, refs):
    academic = AcademicService()
    academic.visible = {"S001"}

    async def read(task, actor, request_id):
        assert task.known_fields["student_name"] == "张晨"
        return RecordBatch(actor, task.id, "该生有待核实的预警记录。", refs)

    config = settings(tmp_path, intent_preview=True, academic_base_url="http://academic-test",
                      academic_harness_token="service-token", academic_counselor_map={"teacher_a": "academic-owner"})
    with TestClient(create_app(config, semantic_review=allow_review, record_reader=read,
                               academic_transport=httpx.MockTransport(academic))) as client:
        path = create_session(client)
        body = {"message": "张晨有没有学业预警？", "client_message_id": "check"}
        frames = events(client.post(path, headers=OWNER, json=body))
        if refs == ("xh:S001",):
            assert frames[-1][1]["status"] == "answered" and "待核实" in str(frames)
            academic.visible.clear()
            frames = events(client.post(path, headers=OWNER, json=body))
        assert frames[-1][1]["status"] == "denied"
        assert "待核实" not in str(frames)
        assert "待核实" not in client.get(path, headers=OWNER).text
