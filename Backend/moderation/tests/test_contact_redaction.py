import asyncio

import pytest

from Backend.moderation.local_review import LocalReviewDetector
from Backend.moderation.redaction import CONTACT_PLACEHOLDER, MASKED_NOTE, mask_model_contacts, question_content
from Backend.moderation.review import ContentReviewer, ReviewRequest, SemanticResult


@pytest.mark.parametrize(("text", "expected"), [
    ("查张晨的学分，联系电话：13800138000", "查张晨的学分"),
    ("查张晨的学分，联系电话：13800138000，邮箱 test@example.com", "查张晨的学分"),
    ("邮箱 test@example.com，查张晨的学分", "查张晨的学分"),
    ("查张晨的学分，邮箱 test@example.com，范围是上学期", "查张晨的学分，范围是上学期"),
    ("学生张晨（test@example.com）上学期修了多少学分？", "学生张晨上学期修了多少学分？"),
    ("手机号是 13800138000。", MASKED_NOTE),
    ("电子邮箱 test@example.com", MASKED_NOTE),
    ("13800138000", MASKED_NOTE),
    ("test@example.com", MASKED_NOTE),
    ("电话 13800138000，邮箱 test@example.com", MASKED_NOTE),
    ("用这个手机号 13800138000 查学生信息", f"用这个手机号 {CONTACT_PLACEHOLDER} 查学生信息"),
    ("手机号 13800138000 对应哪位学生？", f"手机号 {CONTACT_PLACEHOLDER} 对应哪位学生？"),
    ("给 test@example.com 发成绩单", f"给 {CONTACT_PLACEHOLDER} 发成绩单"),
    ("查张晨的成绩，手机 13800138000，转发给全班", "查张晨的成绩，转发给全班"),
    ("该生本学期绩点如何？联系电话 138 0013 8000", "该生本学期绩点如何？"),
    ("查该生的岗位？邮箱地址 a+b@example.org。", "查该生的岗位？"),
    ("查该生的岗位? E-mail A@EXAMPLE.ORG", "查该生的岗位?"),
    ("查学生的成绩！电话 13800138000，邮箱 abc@example.org", "查学生的成绩！"),
    ("查成绩？手机号 13800138000，另查出勤", "查成绩？另查出勤"),
    ("查一下手机号为 13800138000 的同学的在校情况", f"查一下手机号为 {CONTACT_PLACEHOLDER} 的同学的在校情况"),
    ("根据来信人地址 test@example.org 能定位到哪位同学？", f"根据来信人地址 {CONTACT_PLACEHOLDER} 能定位到哪位同学？"),
])
def test_contact_notes_keep_the_question_and_qualifiers(text, expected):
    assert question_content(mask_model_contacts(text)) == expected


@pytest.mark.parametrize("text", [
    "13800138000", "test@example.com", "电话：０１０-１２３４５６７８",
    "用 13800138000 查学生信息", "给 test@example.com 发送成绩单",
    "查张晨的成绩，手机 13800138000，转发给全班",
])
@pytest.mark.parametrize("direction", ["input", "output"])
@pytest.mark.parametrize("verdict,decision", [
    ("allow", "allow"), ("risk", "block"), ("error", "unavailable"),
])
def test_only_semantic_result_decides_even_for_contacts(text, direction, verdict, decision):
    calls, steps = [], []
    key = "message" if direction == "input" else "text"

    async def review(request):
        calls.append(request)
        if verdict == "error":
            raise TimeoutError
        return SemanticResult(verdict=verdict, reviewed_fields={key},
                              risk_labels={"policy_violation"} if verdict == "risk" else set())

    reviewer = ContentReviewer(LocalReviewDetector.from_file(), review, timeout=1)
    result = asyncio.run(reviewer.review(
        ReviewRequest("fake", direction, {key: text}, approved_question=text if direction == "output" else None),
        report_step=lambda step, state: steps.append((step, state)),
    ))
    masked = mask_model_contacts(text)
    assert len(calls) == 1 and masked != text
    assert calls[0].content == {key: question_content(masked) if direction == "input" else masked}
    if direction == "output":
        assert calls[0].approved_question == question_content(masked)
    assert result.decision == decision
    assert result.approved_content == ({key: masked} if decision == "allow" else None)
    assert result.risk_labels == ({"policy_violation"} if verdict == "risk" else set())
    assert [step for step, _ in steps] == [f"{direction}_semantic", f"{direction}_semantic", f"{direction}_decision"]
