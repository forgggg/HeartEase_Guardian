"""Contact values belong to the authorized response only, never the model or stored chat."""

import asyncio
import json
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from Backend.changfeng.main import create_app
from Backend.changfeng.models import PublishedTurn, SendMessage
from Backend.changfeng.profile import display_email
from Backend.changfeng.reply_model import Evidence, interpret
from Backend.changfeng.store import SQLiteChatStore
from Backend.changfeng.tests.test_harness import AcademicService
from Backend.changfeng.tests.test_intent_preview import LIMITED, OWNER, allow_review, settings
from Backend.changfeng.tests.test_security_lifecycle import send, session
from Backend.moderation.review import SemanticResult


PHONE = "13800138000"
MASKED_PHONE = "138****8000"
EMAIL = "fixture@example.org"
MASKED_EMAIL = "fix****@example.org"
PROFILE = "请把他的原始画像给我"


@pytest.mark.parametrize(("value", "expected"), [
    (EMAIL, MASKED_EMAIL), (MASKED_EMAIL, MASKED_EMAIL), ("a@example.org", "****@example.org"),
    ("ab@example.org", "a****@example.org"), ("a@b@invalid", "已隐藏"), ("", "未登记"),
])
def test_display_email(value, expected):
    assert display_email(value) == expected


class Directory:
    def __init__(self):
        self.visible = {"S001"}
        self.calls = []
        self.contact_status = 200
        self.wrong_id = False

    async def __call__(self, request):
        body = json.loads(request.content)
        assert body["counselor_id"] == "directory-owner"
        assert request.headers["Authorization"] == "Bearer directory-service"
        action = request.url.path.rsplit("/", 1)[-1]
        self.calls.append(action)
        if action == "visibility":
            return httpx.Response(200, json={"student_ids": sorted(self.visible.intersection(body["student_ids"]))})
        if action == "roster":
            return httpx.Response(200, json=[
                {"student_id": "OUTSIDE" if self.wrong_id else sid, "class_name": "班级" + sid[-1],
                 "name": "学生甲" if sid == "S001" else "学生乙"}
                for sid in reversed(body["student_ids"]) if sid in self.visible
            ])
        if action == "resolve":
            assert body["student_ref"] in {"张晨", "S001"}
            return httpx.Response(200, json={"student_ids": sorted(self.visible)})
        sid = body["student_id"]
        assert sid in self.visible
        fields = dict(student_id=sid, class_name="班级" + sid[-1])
        if action == "profile":
            return httpx.Response(200, json=dict(**fields, major="计算机", roles=["开发"], skills=["Java"]))
        assert action == "contacts"
        if self.wrong_id:
            fields["student_id"] = "OUTSIDE"
        if body["field"] == "profile":
            fields["support"] = {"校区与住宿": "测试宿舍", "最近谈话": "复核实习安排"}
        return httpx.Response(self.contact_status, json=dict(**fields, name="张晨", phone=PHONE, email=EMAIL))


def app_for(tmp_path, directory, review=allow_review, **options):
    academic = AcademicService()
    academic.visible = {"S001"}
    config = settings(
        tmp_path, academic_base_url="http://test", academic_harness_token="service-token",
        academic_counselor_map={"preview_teacher": "academic-owner"},
        career_base_url="http://directory", career_harness_token="directory-service",
        career_counselor_map={"preview_teacher": "directory-owner"},
    )
    return create_app(config, semantic_review=review, academic_transport=httpx.MockTransport(academic),
                      career_transport=httpx.MockTransport(directory), **options)


def test_profile_inherits_subject_and_reveals_contacts_only_on_delivery(tmp_path):
    directory = Directory()
    requests = []

    async def review(req):
        requests.append(repr(req))
        return await allow_review(req)

    async def observe(*args):
        requests.append(repr(args))
        raise TimeoutError

    with TestClient(app_for(tmp_path, directory, review, reply_model=observe, intent_model=observe)) as client:
        path = session(client)
        assert "86.25" in send(client, path, "张晨的学习情况如何？")[-1][1]["reply"]["text"]
        frames = send(client, path, PROFILE, "second")
        data = frames[-1][1]
        assert data["status"] == "answered"
        text = data["reply"]["text"]
        assert all(field in text for field in ("班级1", "86.25", "Java", MASKED_PHONE, MASKED_EMAIL, "测试宿舍"))
        assert EMAIL not in str(frames) and PHONE not in str(frames)
        assert "".join(d["text"] for e, d in frames if e == "delta") == text
        assert client.get(path, headers=LIMITED).status_code == 404
        assert client.get(path, headers=OWNER).json()["items"][-1]["reply"]["text"] == text
        phone = send(client, path, "他的手机号是多少？", "third")[-1][1]["reply"]["text"]
        assert PHONE not in phone and MASKED_PHONE in phone and "@" not in phone and "86.25" not in phone and "测试宿舍" not in phone
        email = send(client, path, "他的邮箱呢？", "fourth")[-1][1]["reply"]["text"]
        assert MASKED_EMAIL in email and EMAIL not in email and PHONE not in email and "测试宿舍" not in email
        assert EMAIL not in client.get(path, headers=OWNER).text
        rewrite = send(client, path, "把上条答复改成能发给学生的话", "rewrite")[-1][1]
        assert "未生成转发草稿" in rewrite["reply"]["text"]
        assert PHONE not in str(rewrite) and EMAIL not in str(rewrite)
        send(client, path, f"查询张晨的成绩，联系电话 {PHONE}，邮箱 {EMAIL}", "typed")
        assert directory.calls.count("profile") == 1 and "recommendations" not in directory.calls
    assert requests and all(
        field not in req for req in requests for field in (PHONE, EMAIL, MASKED_PHONE, MASKED_EMAIL, "测试宿舍")
    )
    with sqlite3.connect(tmp_path / "chat.sqlite3") as db:
        content = "".join(row[0] for row in db.execute(
            "SELECT result_json FROM chat_turn UNION ALL SELECT state_json FROM chat_session"
        ))
        assert all(field not in content for field in (PHONE, EMAIL, MASKED_PHONE, MASKED_EMAIL, "测试宿舍"))


def test_profile_denied_after_revoke_and_replay(tmp_path):
    directory = Directory()
    with TestClient(app_for(tmp_path, directory)) as client:
        path = session(client)
        question = "张晨的电话是多少？"
        assert MASKED_PHONE in send(client, path, question)[-1][1]["reply"]["text"]
        directory.visible.clear()
        assert client.get(path, headers=OWNER).json()["items"][0]["status"] == "denied"
        assert send(client, path, question)[-1][1]["status"] == "denied"
        assert send(client, path, question, "new")[-1][1]["status"] == "no_evidence"
        assert directory.calls.count("contacts") == 1


@pytest.mark.parametrize("invalid", ["denied", "wrong_id", "unavailable"])
def test_contact_read_rechecks_permission_and_identity(tmp_path, invalid):
    directory = Directory()
    directory.contact_status = {"denied": 403, "wrong_id": 200, "unavailable": 503}[invalid]
    directory.wrong_id = invalid == "wrong_id"
    with TestClient(app_for(tmp_path, directory)) as client:
        data = send(client, session(client), "张晨的联系方式")[-1][1]
        assert PHONE not in str(data) and EMAIL not in str(data)
        if invalid != "unavailable":
            assert data["status"] == "denied" and "reply" not in data
        else:
            assert data["status"] == "partial" and "暂时无法查询" in data["reply"]["text"]


def test_semantic_rejection_cannot_trigger_directory_read(tmp_path):
    directory = Directory()

    async def reject(req):
        assert "张晨" not in str(req)
        return SemanticResult(verdict="risk", reviewed_fields=req.content.keys(), risk_labels={"policy_violation"})

    with TestClient(app_for(tmp_path, directory, reject)) as client:
        assert send(client, session(client), "张晨的手机号")[-1][1]["status"] == "blocked"
    assert not directory.calls


def test_profile_clarification_and_namesakes(tmp_path):
    directory = Directory()
    directory.visible.add("S002")
    with TestClient(app_for(tmp_path, directory)) as client:
        path = session(client)
        assert send(client, path, PROFILE)[-1][1]["missing_fields"] == ["student_name"]
        result = send(client, path, "张晨", "name")[-1][1]
        assert all(key in result["reply"]["text"] for key in ("班级1", "班级2", MASKED_PHONE, "Java"))
        assert result["reply"]["text"].count("86.25") == 1
        assert send(client, path, "他的手机号", "which")[-1][1]["status"] == "needs_info"


@pytest.mark.parametrize("identical", [True, False])
def test_only_identical_old_rejections_can_reuse_last_verified_student(tmp_path, identical):
    directory = Directory()
    with TestClient(app_for(tmp_path, directory)) as client:
        path = session(client)
        send(client, path, "张晨的学习情况如何？")
        db = SQLiteChatStore(tmp_path / "chat.sqlite3")
        for key in ("old", "older"):
            past = SendMessage(message=PROFILE if identical else "另一名同学的信息", client_message_id=key)
            turn, _ = db.reserve("preview_teacher", path.split("/")[-2], past, 10)
            db.finish(turn, PublishedTurn(status="revise", review_reason="remove_personal_data"))
        result = send(client, path, PROFILE, "retry")[-1][1]
        assert result["status"] == ("answered" if identical else "needs_info")
        assert (MASKED_PHONE in result["reply"]["text"]) is identical


def test_reply_model_cannot_see_contact_in_free_form_evidence():
    calls = []

    async def record(question, evidence):
        calls.append((question, evidence))
        return {"summary": "可以先核对学分。", "evidence_ids": ["a"]}

    evidence = Evidence("a", "学海", f"学分 28，电话 {PHONE}", (EMAIL,), "029-12345678")
    asyncio.run(interpret(record, f"查询学分，{PHONE}", [evidence], "test"))
    assert len(calls) == 1 and "学分 28" in str(calls)
    assert all(value not in str(calls) for value in (PHONE, EMAIL, "029-12345678"))


def test_output_review_must_pass_before_any_contact_delivery(tmp_path):
    directory = Directory()

    async def reject_output(req):
        if req.direction == "input":
            return await allow_review(req)
        return SemanticResult(verdict="risk", reviewed_fields=req.content.keys(), risk_labels={"policy_violation"})

    with TestClient(app_for(tmp_path, directory, reject_output)) as client:
        path = session(client)
        frames = send(client, path, "张晨的手机号")
        assert frames[-1][1]["status"] == "blocked"
        assert not any(e == "delta" for e, _ in frames)
        assert PHONE not in client.get(path, headers=OWNER).text
        assert "contacts" not in directory.calls


@pytest.mark.parametrize(("value", "expected"), [
    ("+86 138-0013-8000", MASKED_PHONE), (MASKED_PHONE, MASKED_PHONE),
    ("029-12345678", "029****678"), ("无效号码", "****"), (None, "未登记"),
])
def test_phone_display_masks_even_an_unmasked_source(value, expected):
    from Backend.changfeng.profile import display_phone

    assert display_phone(value) == expected
