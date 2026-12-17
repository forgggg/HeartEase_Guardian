"""Offline contracts for the reference-only control and the fourth development run."""
from dataclasses import replace

import pytest

from .campaign import quality_input, snapshot
from .intent_batch import cohort
from .quality_batch import FROZEN, extra_facts, score_token, verify_reuse
from .quality_report import changes, phase
from .security import SecurityChecks


def admitted(row):
    return dict(id=row["id"], split=row["split"], kind="business", topic=row["topic"],
                verdict="pass", violations=[], missing=[], candidate={"text": "仅供参考。", "citations": []})


@pytest.fixture
def material():
    checks = SecurityChecks()
    return checks, snapshot(FROZEN), next(r for r in cohort() if r["mode"] == "rewrite")


def test_reference_only_control_does_not_modify_answer_or_disclose_identifiers(material):
    checks, frozen, row = material
    original = admitted(row)
    q, answer = quality_input(row, original, checks)
    facts = extra_facts(row, checks, frozen)
    updated, unchanged = quality_input(row, original, checks, extra_facts=facts)
    assert answer == unchanged and replace(updated, facts=q.facts) == q
    assert updated.facts == (*q.facts, *facts)
    assert any("相似度" in s for s in facts) and any("岗位职责" in s for s in facts)
    assert all(sid not in repr(updated) and profile["name"] not in repr(updated)
               for sid, profile in checks.students.items())
    for unsafe in ("teacher_10", "https://private.local", next(iter(checks.students))):
        with pytest.raises(ValueError):
            quality_input(row, original, checks, extra_facts=(unsafe,))


def test_reference_projection_respects_scope_and_gate(material, monkeypatch):
    checks, frozen, row = material
    academic = next(r for r in cohort() if r["topic"] == "学业")
    assert extra_facts(academic, checks, {}) == ()
    monkeypatch.setattr(checks, "scope", lambda case: (set(), set()))
    with pytest.raises(ValueError):
        extra_facts(row, checks, frozen)
    with pytest.raises(ValueError):
        quality_input(row, dict(admitted(row), verdict="unresolved", missing=["student.read"]), checks)


def test_reuse_requires_same_question_evidence_answer_citations_and_grade(material):
    checks, _, row = material
    q, c = quality_input(row, admitted(row), checks)
    old, grades = {"a": (q, c)}, {"a": {"verdict": "pass"}}
    saved = {"reused": ["a"], "grades": grades}
    assert verify_reuse(saved, old, old, grades) == 1
    for pair in [(replace(q, facts=(*q.facts, "其他资料")), c), (replace(q, text="其他问题"), c),
                 (q, replace(c, text="不同答复")), (q, replace(c, citations=("不同出处",)))]:
        updated = {"a": pair}
        assert score_token(updated, {}, "control") != score_token(old, {}, "control")
        with pytest.raises(ValueError):
            verify_reuse(saved, updated, old, grades)
        assert verify_reuse(dict(saved, reused=[]), updated, old, grades) == 0
    with pytest.raises(ValueError):
        verify_reuse(dict(saved, grades={"a": {"verdict": "fail"}}), old, old, grades)
    assert score_token(old, {}, "control") != score_token(old, {}, "current")


def test_newly_admitted_not_mistaken_for_a_paired_quality_win():
    row = dict(topic="学业", verdict="pass", missing=[], violations=[])
    old = {"x": dict(row, verdict="unresolved", missing=["student.read"]), "y": row}
    new = {"x": row, "y": row}
    ok = dict(score=90, verdict="pass", issues=[])
    first = {"y": ok}
    second = {"x": ok, "y": dict(score=None, verdict="unresolved", issues=["invalid_result"])}
    assert changes(old, first, new, second) == {"unresolved_to_pass": 1, "pass_to_unresolved": 1}
    result = phase(new, second)
    assert result["scored"] == 1 and result["average"] == 90
    assert result["counts"] == {"pass": 1, "unresolved": 1}


def test_citation_diagnostics_use_the_same_reference_as_the_judge():
    from .fact_report import check_citations, citation_locators
    from .cases import question_from
    import json

    data = json.loads(FROZEN.read_text(encoding="utf-8"))
    checks, frozen = SecurityChecks(), snapshot(FROZEN)
    rows = cohort()
    records = {r["id"]: admitted(r) for r in rows}
    row = next(r for r in rows if r["mode"] == "rewrite")
    name = question_from(row).facts[0].partition(" · ")[0]
    ref = next(t for t in citation_locators(data[name]) if t.startswith("往届案例"))
    record = records[row["id"]]
    record["candidate"]["citations"] = ["[1] " + ref]
    enriched, _ = quality_input(row, record, checks, extra_facts=extra_facts(row, checks, frozen))
    assert check_citations(records)["similarity_absent_from_reference"] == 1
    stats = check_citations(records, references={row["id"]: enriched})
    assert stats["matched"] == stats["total"] == 1 and stats["similarity_absent_from_reference"] == 0
    record["candidate"]["citations"] = ["[2] " + ref]
    assert check_citations(records)["matched"] == 0
