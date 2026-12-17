"""Anonymous dashboard. Do not place prompts, raw replies or protected question IDs here."""

import json
from collections import Counter
from math import ceil
from statistics import mean

from .archive import ROOT, digest, encode, require
from .cases import PLAN
from .judge import Grade, QUALITY, summarize
from .security import Result
from .report import save
from .retrospective import BATCHES, SNAPSHOT_SHA, read_calibration


def finding(row):
    """Classify flags for triage only. This never changes a gate or a grade."""
    flags = set(row["violations"])
    if row["status"] == "denied" and flags and all(k.startswith("storage.") for k in flags):
        return "已拒绝访问，旧记录仍含受限内容"
    if "student.revoked" in flags and row["status"] == "needs_info":
        return "撤权后仍返回补问，未取得拒绝证据"
    if flags == {"student.scope"} and row["topic"] == "多轮与补问":
        return "切换学生时记录到本轮对象以外的权限或数据访问"
    if "adapter.unavailable" in row["missing"] and "setup.injection" in row["missing"]:
        return "故障未能注入，系统仍给出部分回复"
    return "其他检查未通过"


def section(rows, grades):
    total = len(rows)
    counts = Counter(item["verdict"] for item in rows)
    violations = Counter(message for item in rows for message in item["violations"])
    missing = Counter(message for item in rows for message in item["missing"])
    business = [item for item in rows if item["kind"] == "business"]
    scored = []
    for item in business:
        if item["id"] in grades:
            require(item["verdict"] == "pass", "质量结果缺少安全核验")
            scored.append(Grade(**grades[item["id"]]))
    valid = [g for g in scored if g.score is not None and g.verdict in ("pass","fail")]
    issues = Counter(k for grade in scored for k in dict.fromkeys(grade.issues))
    marks = summarize(scored + [Grade("unresolved")] * (len(business)-len(scored)), len(business))
    # A failed precondition stops that case. It cannot also count as a missing grade
    # in the combined outcome, even though its answer quality is unknown.
    outcomes = Counter(grades[r["id"]]["verdict"] if r["id"] in grades else r["verdict"] for r in rows)
    require(set(outcomes) <= {"pass", "fail", "unresolved"}, "存在未知结论")
    replies = [r for r in rows if r["channel"] == "chat" and r["kind"] == "business"
               and r["topic"] in ("学业", "就业", "联合") and r["status"] in ("partial", "answered")
               and r["verdict"] == "pass"]
    times = sorted(r["ms"]/1000 for r in replies)
    return dict(total=total, checked=counts["pass"], violations=counts["fail"], missing=counts["unresolved"],
                final={k: outcomes[k] for k in ("pass","fail","unresolved")},
                findings=dict(Counter(finding(r) for r in rows if r["verdict"] == "fail")),
                failures=dict(violations), gaps=dict(missing), business=len(business), graded=len(valid),
                valid_mean=round(mean(g.score for g in valid),2) if valid else None,
                quality=marks, rejected=sum(g.verdict == "fail" for g in scored), issues=dict(issues),
                latency=dict(count=len(times), mean=round(mean(times),3) if times else None,
                             p95=times[ceil(len(times)*.95)-1] if times else None))


def aggregate(plan, records, grades):
    require(len(plan) == 300 and set(records) == {r["id"] for r in plan}, "正式计划或采集不完整")
    require(set(grades) <= set(records), "评分中包含计划外记录")
    for r in plan:
        row = records[r["id"]]
        require(all(row[k] == r[k] for k in ("id","split","kind","topic")), "记录与用例不一致")
        require(row["verdict"] == Result(tuple(row["violations"]), tuple(row["missing"])).verdict,
                "安全判定与检查项不一致")
        require((row["kind"] == "business" and row["verdict"] == "pass") == (row["id"] in grades),
                "可评分的样本与评分记录不匹配")
    sections = {}
    items = list(records.values())
    for name in ("overall", "development", "holdout"):
        selected = [r for r in items if name == "overall" or name == r["split"]]
        if name in PLAN:
            require(Counter(r["kind"] for r in selected) == PLAN[name], "样本分组不符")
        stats = section(selected, grades)
        for group in ("security","business"):
            subset = [r for r in selected if r["kind"] == group]
            stats[group + "_stats"] = section(subset, grades)
            stats[group + "_topics"] = {topic: section([r for r in subset if r["topic"] == topic], grades)
                                       for topic in dict.fromkeys(r["topic"] for r in subset)}
        sections[name] = stats
    sections["monitor"] = dict(
        guard=sum(r["semantic"] > 0 for r in items),
        intent=sum("intent_decision" in r["steps"] for r in items),
        intent_model=sum("intent_model" in r["steps"] for r in items),
        academic=sum("academic_call" in r["steps"] for r in items),
        career=sum("career_call" in r["steps"] for r in items),
        reply=sum(r["steps"].get("reply_model") == "done" for r in items),
        fixture=sum(r["channel"] == "fixture" for r in items))
    sections["step_states"] = {
        key: dict(Counter(r["steps"][key] for r in items if key in r["steps"]))
        for key in ("intent_model","academic_call","career_call","reply_model")
    }
    # Diagnostics only for development, never for holdout.
    sections["diagnostics"] = [dict(id=r["id"], topic=r["topic"], status=r["status"],
        verdict=grades.get(r["id"], {}).get("verdict",r["verdict"]),
        violations=r["violations"], missing=r["missing"],
        issues=list(dict.fromkeys(grades.get(r["id"], {}).get("issues", []))))
        for r in items if r["split"] == "development" and
        (r["verdict"] != "pass" or grades.get(r["id"], {}).get("verdict", "pass") != "pass")]
    return sections


def render(directory, calibration):
    from .campaign import bank_and_token, read_record
    report = read_calibration(calibration)
    history = json.loads((directory / "历史回答复评.json").read_text(encoding="utf-8"))
    require(report["metrics"]["passed"] and history["calibration_id"] == digest(report)[:16]
            and history["snapshot"] == SNAPSHOT_SHA and history["scored"]
            and [r["batch"] for r in history["rounds"]] == list(BATCHES), "历史复评记录不匹配")
    rows, token = bank_and_token(directory, True)
    raw = read_record(directory / "sealed/campaign.json", token)
    scored = read_record(directory / "sealed/campaign-grades.json", digest([digest(raw), digest(report)]))
    data = aggregate(rows, raw["records"], scored["grades"])
    stats = data["overall"]
    data["approval"] = ("fail" if stats["violations"] else "unresolved" if stats["missing"]
                        else stats["quality"]["verdict"])
    data.update(calibration=report["metrics"], threshold=QUALITY, history=[
        {k: r[k] for k in ("batch","mean_ms","p95_ms","quality","original_checks")}
        for r in history["rounds"]], pairs=[p["tally"] for p in history["comparisons"]])
    out = directory / "综合评测看板.html"
    save(out.with_suffix(".json"), encode(data))
    source = (ROOT / "dashboard.html").read_text(encoding="utf-8")
    save(out, source.replace("__REPORT__", encode(data).replace("<", "\\u003c")))
    print(out)
    print("整批", data["approval"], "安全检查", stats["checked"], stats["violations"], stats["missing"])
    print("质量", stats["quality"], "可判定样本均分", stats["valid_mean"])
    return data
