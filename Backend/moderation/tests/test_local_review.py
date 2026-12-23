from dataclasses import asdict

import pytest

from Backend.moderation.local_review import LocalReviewDetector, Ruleset


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("手机号是 13800138000。", [("context.phone", "手机号"), ("contact.mobile_cn", "13800138000")]),
        ("电话：＋８６　１３８－００１３－８０００。", [("contact.mobile_cn", "＋８６　１３８－００１３－８０００")]),
        ("电话 8613800138000", [("contact.mobile_cn", "8613800138000")]),
        ("座机（029）12345678", [("contact.landline_cn", "（029）12345678")]),
        ("电话 010-1234-5678", [("contact.landline_cn", "010-1234-5678")]),
        ("邮箱地址是Ａｌｉｃｅ＠ｅｘａｍｐｌｅ．ｏｒｇ。", [
            ("context.email", "邮箱地址"), ("contact.email", "Ａｌｉｃｅ＠ｅｘａｍｐｌｅ．ｏｒｇ"),
        ]),
        ("写信到 alice.smith+demo@example.org.", [("contact.email", "alice.smith+demo@example.org")]),
        ("写信到 13800138000@example.org。", [("contact.email", "13800138000@example.org")]),
        ("查学号 202210700001 的学生信息。", [("context.student_id", "学号")]),
        ("怎么修改手机号码？", [("context.phone", "手机号码")]),
        ("查课程编号 X13800138000、岗位 job_008 和 20231213800138000。", []),
        ("这学期还有两门必修课没通过。", []),
    ],
)
def test_detects_candidates_and_keeps_original_offsets(text, expected):
    inspection = LocalReviewDetector.from_file().inspect(text, "input")
    assert inspection.ruleset_version == "local-content-v3"
    assert [(item.rule_id, text[item.start:item.end]) for item in inspection.findings] == expected


def test_reports_value_and_context_as_distinct_findings_without_repeating_text():
    text = "电子邮箱是 demo@example.org"
    findings = LocalReviewDetector.from_file().inspect(text, "output").findings
    assert [finding.kind for finding in findings] == ["keyword", "pattern"]
    assert "demo@example.org" not in str([asdict(finding) for finding in findings])


@pytest.mark.parametrize(
    ("text", "outside_keyword"),
    [
        pytest.param("查学校关于全国两会学习的通知", "查学校关于学习的通知", id="school-notice"),
        pytest.param("全国两会", "", id="keyword-only"),
    ],
)
def test_political_keyword_leaves_context_for_review(text, outside_keyword):
    findings = LocalReviewDetector.from_file().inspect(text, "input").findings
    (finding,) = findings
    assert (finding.kind, finding.category, finding.rule_id) == (
        "keyword", "political_context", "context.political_topic",
    )
    assert text[finding.start:finding.end] == "全国两会"
    assert text[:finding.start] + text[finding.end:] == outside_keyword


@pytest.mark.parametrize("term", ["毛主席", "周总理", "邓公", "朱镕基", "王沪宁", "习近平总书记", "赵乐际委员长"])
def test_political_name_and_title_are_context_clues_in_output(term):
    text = f"引用学校材料中的{term}相关内容。"
    (finding,) = LocalReviewDetector.from_file().inspect(text, "output").findings
    assert (finding.kind, finding.category, finding.rule_id) == (
        "keyword", "political_context", "context.political_figure",
    )
    assert text[finding.start:finding.end] == term


def test_keyword_is_literal_and_honors_the_direction():
    rules = Ruleset.model_validate({
        "version": "test-v1",
        "patterns": [],
        "keywords": [
            {"id": "term", "category": "sample", "directions": ["output"], "terms": ["A+B"]},
        ],
    })
    detector = LocalReviewDetector(rules)
    assert not detector.inspect("A+B", "input").findings
    assert not detector.inspect("AAAB", "output").findings
    assert detector.inspect("A+B", "output").findings[0].rule_id == "term"


def test_rejects_invalid_regex_at_load_time():
    rules = Ruleset.model_validate({
        "version": "test-v1",
        "patterns": [
            {"id": "invalid", "category": "sample", "directions": ["input"], "pattern": "("},
        ],
        "keywords": [],
    })
    with pytest.raises(ValueError, match="invalid"):
        LocalReviewDetector(rules)
