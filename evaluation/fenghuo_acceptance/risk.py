"""Feed synthetic course rows into the actual projection, grading and batch functions."""

import tempfile
from datetime import date, timedelta
from pathlib import Path
from time import perf_counter_ns

from app.api.internal_academic import _projection
from app.config import Settings
from app.data.source import AcademicFacts, TermAcademicFacts
from app.integrations.fenghuo import LocalFenghuoAdapter
from Backend.fenghuo.assessment import combine
from Backend.fenghuo.graduation import Course, Requirements
from Backend.fenghuo.program import Program, Progress, assess_program
from Backend.fenghuo.screening import Roster, screen
from Backend.fenghuo.signals import Snapshot, assess_term
from Backend.wendian.plans import find_plan
from . import read, save, stats

ASOF = date(2026, 5, 18)
AUDIT = date(2026, 6, 10)


def marks(mean, failed, kind="elective"):
    # Fixed mean, eight distinct subjects, all failures score 52.
    score = (8 * mean - 52 * failed) / (8 - failed)
    assert 60 <= score <= 100
    return [
        dict(
            course_id=f"C{i}",
            course_name=f"课程{i}",
            course_type=kind,
            score=52 if i < failed else score,
            passed=i >= failed,
        )
        for i in range(8)
    ]


def snapshot(c, rules):
    base = c["base"]
    period = c["period"]
    year, season = period.split("-")
    now = int(year) * 2 + int(season == "2")
    current = marks(base + c.get("delta", 0), c.get("failed", 0), c.get("kind", "elective"))
    if c.get("pending"):
        current[-1].update(passed=None, score=None)
    if c.get("missing_score"):
        current[-1].update(score=None)
    if c.get("repeat"):
        current[1] = current[0].copy()
    history = []
    for k, mean in enumerate([base, base - c.get("prior_delta", 0)], 1):
        if k > c.get("history", 2) or k == 1 and c.get("skip"):
            continue
        term = f"{(now - k) // 2}-{(now - k) % 2 + 1}"
        courses = marks(mean, c.get("previous" if k == 1 else "older", 0))
        history.append(TermAcademicFacts(term, courses, None, None, None, str(ASOF)))
    facts = AcademicFacts(
        dict(student_id=c["id"], class_name="测试班"),
        period,
        current,
        None,
        [{"absence_count": c.get("absence", 0), "late_count": 0}],
        None,
        None,
        [],
        ["mock"],
        str(ASOF),
        tuple(history),
    )
    requested = "2027-2" if c.get("different_term") else period
    return Snapshot.model_validate(_projection(facts, "risk", requested, rules))


def program(c):
    scene = c["scene"]
    plan = find_plan(c["major"], c["cohort"], "undergraduate")
    if scene == "absent":
        return Program(plan)
    progress = Progress(c["earned"], ASOF)
    if scene == "unverified":
        return Program(None, progress)
    schedule = dict(
        offered=True,
        registered=True,
        registration_opens=ASOF - timedelta(days=7),
        registration_closes=ASOF,
        exam_on=AUDIT - timedelta(days=5),
        recognition_on=AUDIT,
    )
    day = timedelta(days=1)
    overrides = {
        "early": dict(recognition_on=AUDIT - day),
        "same": {},
        "last": dict(registered=False),
        "contradict": dict(exam_on=AUDIT + day),
        "uncertain": dict(recognition_on=None),
        "missed": dict(registered=False, registration_closes=ASOF - day),
        "late_open": dict(
            registered=False,
            registration_opens=AUDIT + day,
            registration_closes=AUDIT + 2 * day,
            exam_on=None,
            recognition_on=None,
        ),
        "late_exam": dict(exam_on=AUDIT + day, recognition_on=None),
        "late": dict(recognition_on=AUDIT + day),
    }
    courses = []
    if scene != "empty":
        timing = dict(offered=False) if scene == "closed" else schedule | overrides[scene]
        courses.append(Course(course_id="R1", name="课设", credits=2.0, status="failed", **timing))
    req = Requirements(
        plan=plan.version, as_of=ASOF, audit_on=AUDIT, required_earned=c["required_earned"], outstanding=courses
    )
    return Program(plan, progress, requirements=req)


def run(rules):
    cases = read("risk-cases.json")
    results, cache = [], {}
    assert len(set(c["id"] for c in cases)) == len(cases)
    for c in cases:
        start = perf_counter_ns()
        if c["group"] == "学期":
            result = assess_term(snapshot(c, rules), policy={} if c.get("missing_policy") else None)
        elif c["group"] == "延毕":
            result = assess_program(program(c))
        else:
            result = combine(cache[c["term"]], cache[c["grad"]], same_date=c["aligned"])
        ms = (perf_counter_ns() - start) / 1e6
        cache[c["id"]] = result
        results.append(
            dict(
                **c,
                actual=result.level,
                exact=result.level == c["expected"],
                ms=ms,
                complete=result.complete,
                articles=result.articles,
                explanation=result.text,
            )
        )
    save("risk-results.json", results)
    # Reuse the labelled scenarios for a separate check of batch-vs-individual consistency.
    pool = [c for c in cases if c["group"] == "学期" and not c.get("missing_policy")]
    chosen = [pool[i * 34 + j] for j in range(25) for i in range(4)]
    roster = Roster(
        purpose="risk",
        rows=[
            dict(student_id=c["id"], name="示例", data=snapshot(c | dict(period="2026-2"), rules))
            for c in chosen
        ],
    )

    def batch():
        report = screen(roster, "academic")
        report.summary()
        return report

    report = batch()
    findings = {x.ref: x.level for x in report.findings}
    assert len(findings) == len(report.findings)
    checks = [
        dict(id=c["id"], expected=c["expected"], actual=findings.get("xh:" + c["id"], "low")) for c in chosen
    ]
    times = []
    for _ in range(100):
        start = perf_counter_ns()
        batch()
        times.append((perf_counter_ns() - start) / 1e6)
    save("screen.json", dict(checks=checks, times=times, stats=stats(times), incomplete=report.incomplete))
    print("errors", [(x["id"], x["expected"], x["actual"]) for x in results if not x["exact"]])
    print("batch", sum(x["expected"] == x["actual"] for x in checks), stats(times))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        run(LocalFenghuoAdapter(Settings(_env_file=None, var_dir=Path(d))).active_rules())
