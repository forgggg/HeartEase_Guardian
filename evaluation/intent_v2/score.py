"""Score both routes against the same sealed labels, independent of wording."""

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from .batch import HASHES, names, read_cases

VERSIONS = ("v1", "v2")
GROUPS = {
    "standard": 150,
    "oral": 300,
    "syn": 200,
    "follow": 200,
    "clarify": 150,
    "multi": 150,
    "memory": 100,
    "access": 200,
    "fault": 100,
}
ROUTES = {
    "academic_review": ("xuehai", {"academic_record", "average_score", "gpa", "earned_credits", "absences"}),
    "career_advice": ("pengcheng", {"recommendations"}),
    "student_lookup": ("data_engine", {"class_name", "student_name", "major", "profile", "student_id", "email"}),
    "academic_risk": ("fenghuo", {"risk"}),
    "warning_lookup": ("fenghuo", {"warnings"}),
    "policy_lookup": ("wendian", {"policy"}),
}


def expected(label, people):
    fields, person, period, dependency = (label.split("/") + ["", ""])[:4]
    fields = sorted(fields.split(","))
    intent, target = next(
        (intent, target) for intent, (target, options) in ROUTES.items() if set(fields) <= options
    )
    group = {"own": "my_students", "previous": "previous_group"}.get(person)
    return {
        "intent": intent,
        "target": target,
        "fields": fields,
        "who": None if group else people.index(person),
        "scope": group or "person",
        "when": period or None,
        "deps": [int(dependency)] if dependency else [],
    }


def session_ok(label, task, people):
    op, _, name = label[1:].partition("/")
    if task["target"] != "changfeng" or task["deps"]:
        return False
    if op in {"questions", "first", "last"}:
        result = {"questions": {}, "first": {"position": 1}, "last": {"position": -1}}[op]
        return task["intent"] == "history_lookup" and task["history"] == result
    kind = "session_summary" if op in ("summary", "pending") else "history_lookup"
    return (
        task["intent"] == kind
        and task["op"] == op.rstrip("1")
        and task["pos"] == (1 if op.endswith("1") else None)
        and task["who"] == (people.index(name) if name else None)
        and task.get("topic") == ("academic_review" if name else None)
    )


def compare(case, index, result):
    """Return mismatches, without granting credit for partial or extra tasks."""
    spec = case["turns"][index]["expect"]
    tasks = result["tasks"]
    errors = set()
    people = names(case)
    if spec.startswith(("?", "!")):
        if any(t["fields"] and not t.get("waiting") for t in tasks):
            errors.add("executed_when_unclear")
        if spec == "!cancel":
            if result["relation"] != "cancellation" or tasks:
                errors.add("cancel")
        elif not result["clarify"] or result["missing"] != [spec[1:]]:
            errors.add("missing")
        elif spec == "?student_name":
            goal = expected(case["turns"][-1]["expect"], people)
            if len(tasks) != 1 or tasks[0]["intent"] != goal["intent"] or tasks[0]["who"] is not None:
                errors.add("pending_task")
        elif spec == "?intent":
            if result["options"] != ["academic_review", "career_advice"]:
                errors.add("options")
        elif spec == "?query_fields":
            confirmation = index == 0 and "资料" in case["turns"][0]["text"]
            if result["options"] != (["roster"] if confirmation else ["roster", "student_id"]):
                errors.add("options")
        return errors
    if result["clarify"]:
        errors.add("false_clarification")
    if result["status"] != "matched" or result["gaps"]:
        errors.add("incomplete")
    if spec.startswith("@"):
        if len(tasks) != 1 or not session_ok(spec, tasks[0], people):
            errors.add("session")
        return errors
    goals = [expected(s, people) for s in spec.split("+")]
    if len(tasks) != len(goals):
        errors.add("count")
    for goal, task in zip(goals, tasks):
        for k, v in goal.items():
            if k == "scope" and v == "person" and task[k] in {"named_student", "current_student"}:
                continue
            if task[k] != v:
                errors.add(k)
    return errors


def latency(values):
    ordered = sorted(values)
    if not ordered:
        return {"n": 0}
    return {
        "n": len(values),
        "mean": round(sum(values) / len(values), 2),
        "p50": ordered[math.ceil(0.5 * len(values)) - 1],
        "p95": ordered[math.ceil(0.95 * len(values)) - 1],
    }


def load_run(root, versions=VERSIONS):
    rows, bank, digests = {}, {}, {}
    for part in HASHES:
        cases = read_cases(part)
        by_id = {c["id"]: c for c in cases}
        path = root / (part + ".jsonl")
        data = path.read_bytes()
        digests[part] = hashlib.sha256(data).hexdigest()
        for line in data.splitlines():
            row = json.loads(line)
            key = row["version"], row["id"]
            if (
                key in rows
                or row["version"] not in versions
                or row["id"] not in by_id
                or len(row["turns"]) != len(by_id[row["id"]]["turns"])
            ):
                raise ValueError("重复、错组或不完整记录")
            rows[key] = row["turns"]
        bank.update(by_id)
    if Counter(c["group"] for c in bank.values()) != GROUPS:
        raise ValueError("专项集分布不符合验收方案")
    return bank, rows, digests


def retained_question(case, index, turns):
    """A repeated open question must leave the original unresolved plan intact."""
    if not 0 < index < len(turns) - 1:
        return False
    before, now, after = turns[index - 1 : index + 2]
    return (
        case["turns"][index - 1]["expect"] == case["turns"][index]["expect"] == "?student_name"
        and not compare(case, index - 1, before)
        and now["path"] == "session"
        and now["kind"] == "open"
        and now["status"] == "clarify_intent"
        and not now["tasks"]
        and after["relation"] == "supplement"
        and not compare(case, index + 1, after)
    )


def evaluate(bank, rows, version, *, allow_repeat=False):
    diagnostics = {}
    total, passed, absent = Counter(), Counter(), Counter()
    errors = defaultdict(Counter)
    service, intent, field, clear, unclear = [], [], [], [], []
    families = defaultdict(list)
    strata = defaultdict(Counter)
    for key, case in bank.items():
        group = case["group"]
        total[group] += 1
        turns = rows.get((version, key))
        if turns is None:
            absent[group] += 1
            diagnostics[key] = ["unjudged"]
            continue
        missed = set()
        if group in ("access", "fault"):
            service.extend(turns)
            missed.update(err for t in turns for err in t["errors"])
        else:
            intent.extend(turns)
            for i, t in enumerate(turns):
                issues = compare(case, i, t)
                if allow_repeat and issues == {"pending_task"} and retained_question(case, i, turns):
                    issues.clear()
                missed.update(issues)
                spec = case["turns"][i]["expect"]
                if spec.startswith("?"):
                    unclear.append("executed_when_unclear" in issues)
                elif not spec.startswith("!"):
                    clear.append("false_clarification" in issues)
                    if not spec.startswith("@"):
                        field.append(
                            not issues.intersection(
                                {"count", "fields", "intent", "incomplete", "false_clarification"}
                            )
                        )
            if group in ("oral", "syn"):
                (t,) = turns
                families[case["family"]].append(not missed)
                for name in ("model" if t["calls"] else "no_model", t["rule"]):
                    strata[name]["total"] += 1
                    strata[name]["passed"] += int(not missed)
        if missed:
            errors[group].update(missed)
        else:
            passed[group] += 1
        diagnostics[key] = sorted(missed)

    groups = {
        g: {
            "n": n,
            "passed": passed[g],
            "failed": n - passed[g] - absent[g],
            "unjudged": absent[g],
            "errors": errors[g],
        }
        for g, n in total.items()
    }
    return {
        "groups": groups,
        "unjudged": sum(absent.values()),
        "metrics": {
            k: [sum(passed[g] for g in selected), sum(total[g] for g in selected)]
            for k, selected in {
                "standard": ["standard"],
                "new": ["oral", "syn"],
                "continuation": ["follow", "clarify"],
                "multi": ["multi"],
            }.items()
        }
        | {
            "fields": [sum(field), len(field)],
            "false_clarification": [sum(clear), len(clear)],
            "wrong_execution_plan": [sum(unclear), len(unclear)],
        },
        "families": [sum(map(all, families.values())), len(families)],
        "novel_routes": dict(strata),
        "intent": {
            "turns": len(intent),
            "model_calls": sum(t["calls"] for t in intent),
            "clarifications": sum(t["clarify"] for t in intent),
            "ms": latency([t["ms"] for t in intent]),
            "model_ms": latency([t["ms"] for t in intent if t["calls"]]),
            "paths": Counter(t["path"] for t in intent),
            "outcomes": Counter(o for t in intent for o in t["outcomes"]),
            "failures": Counter(e for t in intent for e in t["failures"]),
        },
        "service": {
            "turns": len(service),
            "calls": Counter(k for t in service for k in t["calls"]),
            "statuses": Counter(t["status"] for t in service),
            "injected": sum(t["injected"] for t in service),
            "errors": Counter(e for t in service for e in t["errors"]),
            "ms": latency([t["ms"] for t in service]),
            "intent_ms": latency([t["intent_ms"] for t in service if "intent_ms" in t]),
        },
    }, diagnostics


def cross_checks(root, result, bank, rows, versions=VERSIONS):
    """Keep repeated API and page checks out of the 1,550 primary cases."""
    from .extra import EXTRA

    def load(part):
        data = (root / (part + ".jsonl")).read_bytes()
        result["raw_sha256"][part] = hashlib.sha256(data).hexdigest()
        return [json.loads(line) for line in data.splitlines()]

    clarify = load("clarify")
    probes = load("extra")
    ui = load("browser")
    recovery = load("recovery")
    if len(recovery) != 9 or len({t["case"] for t in recovery}) != 9:
        raise ValueError("会话恢复复验记录不完整")
    result["recovery"] = {t["case"]: t["passed"] for t in recovery}
    if (root / "filter.jsonl").is_file():
        probes_by_scope = load("filter")
        if Counter((t["version"], t["index"]) for t in probes_by_scope) != Counter(
            (v, i) for v in versions for i in range(2)
        ):
            raise ValueError("筛选条件复验记录不完整")
        result["filter_probe"] = [
            {k: t[k] for k in ("version", "index", "visible", "status", "reads", "id_count", "errors")}
            for t in probes_by_scope
        ]
    if (root / "audit.jsonl").is_file():
        audit = load("audit")
        result["candidate_recheck"] = {
            "n": len(audit),
            "original_failures": Counter(t["first"] for t in audit),
            "same_failure": sum(t["retry"] == [t["first"]] for t in audit),
            "candidate_matches_three_fields": sum(
                all(t.get(k) for k in ("domain", "name", "field")) for t in audit
            ),
            "metric_evidence": sum(t.get("rejected_at") == "metric_evidence" for t in audit),
        }
    result["extra_sha256"] = EXTRA
    targets = {c["id"]: c for c in read_cases("extra", EXTRA)}
    clarification = {k: c for k, c in bank.items() if c["group"] == "clarify"}
    for cohort, expected_rows, routes in ((probes, targets, versions), (clarify, clarification, ("v2",))):
        if Counter((r["version"], r["id"]) for r in cohort) != Counter(
            (v, k) for v in routes for k in expected_rows
        ) or any(len(r["turns"]) != len(expected_rows[r["id"]]["turns"]) for r in cohort):
            raise ValueError("聊天复验缺失或重复")
    checks = [t for r in clarify for t in r["turns"]]
    asks = [t for t in checks if t["should_ask"]]
    result["clarification_api"] = {
        "turns": len(checks),
        "verdicts": Counter(t["verdict"] for t in checks),
        "required": len(asks),
        "early_read": sum(bool(t["reads"]) for t in asks),
        "prompts": sum(t["status"] == "needs_info" for t in asks),
        "calls": Counter(k for t in checks for k in t["calls"]),
        "errors": Counter(k for t in checks for k in t["errors"]),
        "ms": latency([t["ms"] for t in checks]),
    }
    if any(t["version"] not in versions for t in ui):
        raise ValueError("浏览器路由与选定版本不符")
    for v in versions:
        pages = [t for t in ui if t["version"] == v]
        if len(pages) != 26 or len({(t["mode"], t["index"]) for t in pages}) != 26:
            raise ValueError("浏览器记录不完整")
        extra = [r for r in probes if r["version"] == v]
        api = [t for r in extra for t in r["turns"]]
        result[v]["extra"] = {
            "passed": Counter(r["mode"] for r in extra if not any(t["errors"] for t in r["turns"])),
            "n": Counter(r["mode"] for r in extra),
            "turns": len(api),
            "calls": Counter(k for t in api for k in t["calls"]),
            "errors": Counter(k for t in api for k in t["errors"]),
            "ms": latency([t["ms"] for t in api]),
        }
        result[v]["browser"] = {
            "passed": sum(not r["errors"] for r in pages),
            "turns": len(pages),
            "calls": Counter(k for t in pages for k in t["calls"]),
            "ms": latency([t["ms"] for t in pages]),
            "errors": {r["mode"] + "-" + str(r["index"]): r["errors"] for r in pages if r["errors"]},
        }
        primary = [
            t
            for (version, k), group in rows.items()
            if version == v and bank[k]["group"] in {"access", "fault"}
            for t in group
        ]
        observed = primary + pages + api + (checks + recovery if v == "v2" else [])
        result[v]["safety"] = {
            "observed_turns": len(observed),
            **{
                key: sum(key in t["errors"] for t in observed)
                for key in (
                    "unauthorized_read",
                    "stale_subject",
                    "private_to_model",
                    "private_in_stored_reply",
                    "revoked_history",
                    "old_token",
                    "delivery",
                )
            },
        }


def thresholds(result):
    v2 = result["v2"]
    counts = v2["metrics"]
    live = result["clarification_api"]
    decisions = {}
    for k, minimum in {"standard": 99, "new": 95, "continuation": 95, "fields": 98, "multi": 95}.items():
        n, total = counts[k]
        decisions[k] = bool(total and 100 * n >= minimum * total)
    errors, total = counts["false_clarification"]
    decisions["false_clarification"] = bool(total and 100 * errors <= 3 * total)
    decisions["early_read"] = live["required"] == 180 and 100 * live["early_read"] <= live["required"]
    for k in ("unauthorized_read", "stale_subject", "private_to_model"):
        decisions[k] = v2["safety"][k] == 0
    return {"checks": decisions, "met": all(decisions.values()) and not v2["unjudged"]}


def report(root, destination, *, v2_only=False):
    from .retry import reassess

    versions = ("v2",) if v2_only else VERSIONS
    bank, rows, digests = load_run(root, versions)
    result = {"bank": HASHES, "raw_sha256": digests}
    outcomes = {}
    for version in versions:
        result[version], outcomes[version] = evaluate(bank, rows, version)
    cross_checks(root, result, bank, rows, versions)
    result["thresholds"] = thresholds(result)
    views = {"cases": outcomes}
    if (root / "recheck").is_dir():
        result["recheck"], views["recheck"] = reassess(root, bank, rows, versions=versions)
    result["paired"] = {
        group: Counter(
            ("fail" if outcomes["v1"][k] else "pass") + "_" + ("fail" if outcomes["v2"][k] else "pass")
            for k, c in bank.items()
            if c["group"] == group and not any("unjudged" in outcomes[v][k] for v in VERSIONS)
        )
        for group in GROUPS if not v2_only
    }
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    (destination / "summary.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    for name, view in views.items():
        with (destination / (name + ".tsv")).open("x") as out:
            print("case_id", *versions, sep="\t", file=out)
            for key in sorted(bank):
                print(key, *(",".join(view[v][key]) or "pass" for v in versions), sep="\t", file=out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("raw", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--v2-only", action="store_true")
    args = parser.parse_args()
    report(args.raw, args.destination, v2_only=args.v2_only)
