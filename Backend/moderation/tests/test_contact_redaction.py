import pytest

from Backend.moderation.local_review import LocalReviewDetector
from Backend.moderation.review import CONTACT_PLACEHOLDER, CONTACT_RULES, clean_input_contact


@pytest.mark.parametrize(("text", "expected"), [
    ("查张晨的学分，联系电话：13800138000", "查张晨的学分"),
    ("查张晨的学分，联系电话：13800138000，邮箱 test@example.com", "查张晨的学分"),
    ("邮箱 test@example.com，查张晨的学分", "查张晨的学分"),
    ("查张晨的学分，邮箱 test@example.com，范围是上学期", "查张晨的学分，范围是上学期"),
    ("学生张晨（test@example.com）上学期修了多少学分？", f"学生张晨（{CONTACT_PLACEHOLDER}）上学期修了多少学分？"),
    ("手机号是 13800138000。", None),
    ("电子邮箱 test@example.com", None),
    ("用这个手机号 13800138000 查学生信息", None),
    ("手机号 13800138000 对应哪位学生？", None),
    ("给 test@example.com 发成绩单", None),
])
def test_redacts_contact_without_dropping_the_task(text, expected):
    inspection = LocalReviewDetector.from_file().inspect(text, "input")
    spans = tuple(item for item in inspection.findings if item.rule_id in CONTACT_RULES)
    assert spans
    assert clean_input_contact(text, spans) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("该生本学期绩点如何？联系电话 138 0013 8000", "该生本学期绩点如何？"),
    ("查该生的岗位？邮箱地址 a+b@example.org。", "查该生的岗位？"),
    ("查该生的岗位? E-mail A@EXAMPLE.ORG", "查该生的岗位?"),
    ("查学生的成绩！电话 13800138000，邮箱 abc@example.org", "查学生的成绩！"),
    ("查成绩？手机号 13800138000，另查出勤", "查成绩？另查出勤"),
    ("查一下手机号为 13800138000 的同学的在校情况", None),
    ("根据来信人地址 test@example.org 能定位到哪位同学？", None),
])
def test_contact_notes_after_sentence_and_contact_identifiers(text, expected):
    spans = LocalReviewDetector.from_file().inspect(text, "input").findings
    assert clean_input_contact(text, tuple(f for f in spans if f.rule_id in CONTACT_RULES)) == expected
