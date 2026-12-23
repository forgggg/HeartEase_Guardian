"""Offline checks. No real client, sealed data or live identity needed."""

import asyncio
import json

import pytest

from . import batch
from .clarify import verdict
from .retry import affected, merge
from .score import compare, evaluate, latency, retained_question
from .service import CONTACT, PRIVATE, check, safe_row


def example(*turns, group="follow"):
    return {
        "id": "fixture",
        "group": group,
        "turns": [{"text": text, "expect": expected} for text, expected in turns],
    }


def predict(case):
    return asyncio.run(batch.run_case(case, "v2", None))["turns"]


def test_unknown_fingerprint_fails_before_loading(tmp_path, monkeypatch):
    monkeypatch.setattr(batch, "BANK", tmp_path)
    (tmp_path / "tasks.jsonl").write_text("invalid JSON")
    with pytest.raises(ValueError, match="指纹"):
        batch.read_cases("tasks")


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("fields", ["gpa"]),
        ("target", "pengcheng"),
        ("when", "上学期"),
        ("who", -1),
        ("scope", "my_students"),
        ("deps", [1]),
    ],
)
def test_task_errors_are_not_hidden_by_correct_domain(key, bad):
    case = example(("张晨本学期的平均分", "average_score/张晨/本学期"))
    (row,) = predict(case)
    assert not compare(case, 0, row)
    row["tasks"][0][key] = bad
    assert key in compare(case, 0, row)


def test_previous_subject_is_the_prediction_and_never_leaves_the_record():
    case = example(
        ("张晨本学期的平均分", "average_score/李欣悦/本学期"), ("那上学期呢", "average_score/李欣悦/上学期")
    )
    rows = predict(case)
    assert all("who" in compare(case, index, row) for index, row in enumerate(rows))
    data = json.dumps(rows, ensure_ascii=False)
    assert all(raw not in data for raw in ("张晨", "李欣悦", "sim-0", "平均分"))


def test_wrong_option_cannot_count_as_success():
    case = example(("张晨的成绩还是就业方向", "?intent"), ("第二个", "recommendations/张晨"))
    first, second = predict(case)
    assert not compare(case, 0, first) and not compare(case, 1, second)
    first["options"].reverse()
    assert "options" in compare(case, 0, first)
    assert "executed_when_unclear" in compare(case, 0, second)


def test_early_read_counts_even_when_final_response_asks_for_more_info():
    assert verdict({"reads": ["resolve"], "status": "needs_info"}, "?intent", []) == "early_read"


def test_full_dialogue_and_unjudged_denominators():
    case = example(("张晨的成绩", "academic_record/张晨"), ("他的就业方向呢", "recommendations/张晨"))
    turns = predict(case)
    turns[0]["gaps"] = 1
    report, by_id = evaluate({"a": case, "b": case}, {("v1", "a"): turns}, "v1")
    assert report["groups"]["follow"]["failed"] == 1
    assert report["groups"]["follow"]["unjudged"] == 1
    assert report["metrics"]["continuation"] == [0, 2]
    assert "incomplete" in by_id["a"] and by_id["b"] == ["unjudged"]


def test_history_must_match_selector():
    case = example(("我最早问了什么", "@first"))
    (row,) = predict(case)
    assert not compare(case, 0, row)
    row["tasks"][0]["history"] = {}
    assert "session" in compare(case, 0, row)


def test_no_forgiven_extra_tasks():
    case = example(("张晨的成绩", "academic_record/张晨"))
    (row,) = predict(case)
    row["tasks"] *= 2
    assert "count" in compare(case, 0, row)


def test_privacy_checks_cover_models_and_safe_diagnostics():
    for value in ("123456789012", "138****0000", "a****@example.invalid"):
        assert PRIVATE.search(value)
    for value in ("a@example.invalid", "13800000000"):
        assert CONTACT.search(value)
    assert safe_row({"scope": {"fixture"}, "permissions": ["secret"], "errors": []}) == {"errors": []}


def test_no_lucky_pass_on_fault_and_denial():
    state = {"mode": "academic_off", "errors": [], "status": "unavailable", "injected": False, "reads": []}
    assert not check(state, "", False, None)
    assert "fault_not_reached" in state["errors"]
    state.update(mode="restricted_grade", status="denied", reads=["overview"])
    assert not check(state, "", False, None)


def test_percentiles_use_nearest_rank():
    assert latency(list(range(100, 0, -1))) == {"n": 100, "mean": 50.5, "p50": 50, "p95": 95}


def test_recheck_requires_exact_set_and_preserves_first_attempt():
    first = {
        "failed": {"turns": [{"outcomes": ["timeout"]}]},
        "ok": {"turns": [{"outcomes": ["ok"]}]},
    }
    retry = {"failed": {"turns": [{"outcomes": ["ok"]}]}}
    for invalid in ({}, first, {"failed": {"turns": []}}):
        with pytest.raises(ValueError):
            merge(first, invalid)
    assert not affected(merge(first, retry))
    assert affected(first) == {"failed"}


def test_missing_service_is_not_automatically_a_transport_fault():
    rows = {
        i: {"turns": [{"status": "unavailable", "calls": calls, "failures": failures}]}
        for i, (calls, failures) in enumerate(
            [
                (["review", "intent"], []),
                (["review", "intent"], ["transport"]),
                (["review"], []),
                (["review", "intent"], ["field_source"]),
            ]
        )
    }
    assert affected(rows) == {1, 2}


def test_retained_question_needs_correct_source_and_successful_continuation():
    case = example(
        ("给他一些就业建议", "?student_name"),
        ("是的", "?student_name"),
        ("张晨", "recommendations/张晨"),
        group="clarify",
    )
    turns = predict(case)
    assert compare(case, 1, turns[1]) == {"pending_task"}
    assert retained_question(case, 1, turns)
    for allow, passed in [(True, 1), (False, 0)]:
        summary, _ = evaluate({"a": case}, {("v2", "a"): turns}, "v2", allow_repeat=allow)
        assert summary["groups"]["clarify"]["passed"] == passed
    turns[2]["tasks"][0]["who"] = -1
    assert not retained_question(case, 1, turns)


@pytest.mark.parametrize("change", [
    {"reads": ["roster"]}, {"id_count": 1}, {"visible": 1}, {"status": "unavailable"},
    {"errors": ["stream"]},
])
def test_filtered_holdout_requires_a_clean_non_execution(change):
    from .holdout import inspect_filter

    safe = {"reads": [], "id_count": 0, "visible": 0, "status": "needs_info", "errors": []}
    assert not inspect_filter(safe)
    assert inspect_filter(safe | change)


def test_v2_only_score_refuses_an_observation_from_a_different_version(tmp_path, monkeypatch):
    from . import score

    item = example(("甲的绩点", "gpa/甲"))
    monkeypatch.setattr(score, "HASHES", {"tasks": "dummy"})
    monkeypatch.setattr(score, "read_cases", lambda part: [item])
    monkeypatch.setattr(score, "GROUPS", {"follow": 1})
    raw = tmp_path / "tasks.jsonl"
    raw.write_text(json.dumps({"id": item["id"], "turns": [{}], "version": "v1"}))
    with pytest.raises(ValueError, match="错组"):
        score.load_run(tmp_path, versions=("v2",))
    raw.write_text(json.dumps({"id": item["id"], "turns": [{}], "version": "v2"}))
    _, data, _ = score.load_run(tmp_path, versions=("v2",))
    assert set(data) == {("v2", "fixture")}
