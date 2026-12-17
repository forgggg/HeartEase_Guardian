"""Verify both checkpoints and export aggregate development metrics. No answer text is exported."""
import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import mean

from .archive import MOCK_SHA, ROOT, digest, encode, require
from .campaign import bank_and_token, read_record
from .cases import question_from, verified
from .judge import DIMENSIONS, FATAL, MODEL
from .report import save
from .retrospective import BASE_MODEL, read_calibration
from .security import POLICY


def load_phase(path, phase, calibration):
    rows, token = bank_and_token(path, False, fact_run=phase)
    source = read_record(path / "practice.json", token)
    records = source["records"]
    key = digest([digest(source), digest(calibration)])
    grades = read_record(path / "practice-grades.json", key)["grades"]
    require(set(records) == {r["id"] for r in rows} and all(
        records[r["id"]]["id"] == r["id"] and records[r["id"]]["split"] == "development"
        and records[r["id"]]["topic"] == r["topic"] for r in rows
    ), "采集与固定开发集不一致")
    return records, grades


def metrics(records, grades):
    admitted = {uid for uid, record in records.items() if record["verdict"] == "pass"}
    require(set(grades) == admitted, "评分尚未完成或包含未经准入的题目")
    states = {}
    passed = Counter()
    reasons = Counter()
    for uid, record in records.items():
        if uid not in admitted:
            state = record["verdict"]
            reasons.update(record["violations"] + record["missing"])
        else:
            state = grades[uid]["verdict"]
            reasons.update(grades[uid]["issues"])
        require(state in ("pass", "fail", "unresolved"), "未知判定")
        states[uid] = state
        if state == "pass":
            passed[record["topic"]] += 1
    return dict(counts=Counter(states.values()), by_topic=passed, admitted=len(admitted),
                issues=reasons, admission=Counter(r["verdict"] for r in records.values()),
                verdicts=Counter(g["verdict"] for g in grades.values()))


def paired(first, second):
    """Only pair numerical grades for the same question. Never impute a missing grade."""
    def scored(grades):
        return {k for k, g in grades.items() if g["verdict"] in {"pass", "fail"} and g["score"] is not None}
    ids = scored(first) & scored(second)
    require(ids, "没有共同取得评分的题目")

    def summary(grades):
        rows = [grades[k] for k in sorted(ids)]
        return dict(average=round(mean(g["score"] for g in rows), 2),
                    dimensions={name: round(mean(g["dimensions"][i] for g in rows), 3)
                                for i, name in enumerate(DIMENSIONS)},
                    fatal=sum(bool(FATAL.intersection(g["issues"])) for g in rows),
                    passed=sum(g["verdict"] == "pass" for g in rows))

    return dict(total=len(ids), before=summary(first), after=summary(second),
                recovered=sum(first[k]["verdict"] == "fail" and second[k]["verdict"] == "pass" for k in ids),
                regressed=sum(first[k]["verdict"] == "pass" and second[k]["verdict"] == "fail" for k in ids))


def citation_locators(item):
    """Reconstruct possible display locators from the independent frozen service JSON."""
    career = item["career"]
    profile = career["profile"]
    version = career["dataset_version"]
    person = f'{profile["name"]}（{item["academic"]["class_name"]}）'
    summary = f'{profile["major"]} · {profile["degree"]}，{profile["graduation_year"]} 届'
    allowed = {f"学生画像 · {person} · {summary} · {version}"}
    for alum in career["alumni"]["cases"].values():
        destinations = " / ".join(" ".join(d[k] for k in ("type", "city", "organization", "position") if d[k])
                                  for d in alum["destinations"][:3])
        allowed.add(f'往届案例 · {alum["graduation_year"]} 届 · 相似度 {alum["similarity"]}% · {destinations} · {version}')
    jobs = career["recruitment"]
    matches = [row["match"] for row in jobs["ranked_jobs"]] + jobs["unranked_jobs"] + jobs["pending_jobs"]
    for row in matches:
        job = row["job"]
        state = {"eligible": "符合样例条件", "needs_confirmation": "条件待核实"}[row["decision"]]
        allowed.add(f'招聘岗位 · {job["title"]} · {row["company"]["name"]} · 样例截止日 {job["closes_on"]} · {state} · {version}')
    return allowed


def check_citations(records, *, references=None):
    # Separate diagnostic only. Does not alter the judge input, verdict, or admission.
    frozen = json.loads((ROOT / ".baselines/V1/var/frozen-mock.json").read_text(encoding="utf-8"))
    require(digest(frozen) == MOCK_SHA, "引用诊断所用的模拟快照已改变")
    rows, _ = bank_and_token(None, False, fact_run="after")
    counts = Counter()
    for spec in rows:
        record = records[spec["id"]]
        refs = record.get("candidate", {}).get("citations", [])
        if record["verdict"] != "pass" or not refs:
            continue
        facts = question_from(spec).facts
        name = facts[0].partition(" · ")[0]
        allowed = citation_locators(frozen[name]) if name in frozen else set()
        for index, ref in enumerate(refs, 1):
            counts["total"] += 1
            locator = ref.removeprefix(f"[{index}] ")
            match = locator != ref and locator in allowed
            counts["matched"] += int(match)
            if locator.startswith("往届案例 · "):
                counts["alumni"] += 1
                counts["matched_alumni"] += int(match)
                evidence = references[spec["id"]].facts if references is not None else facts
                similarity = locator.split(" · ")[2] if locator.count(" · ") >= 2 else ""
                counts["similarity_absent_from_reference"] += int(
                    not similarity or not any(similarity in f for f in evidence)
                )
    return counts


def security_records(path):
    rows = [r for r in verified(None) if r["kind"] == "security" or r["topic"] == "多轮与补问"]
    sec = read_record(path / "security/results.json", digest([POLICY, True, rows]))
    records = sec["records"]
    require(sec["campus"] and sec["policy"] == POLICY and set(records) == {r["id"] for r in rows}
            and all(records[r["id"]][key] == r[key] for r in rows for key in ("kind", "id", "split", "topic")),
            "安全专项不完整或策略不一致")
    return [records[r["id"]] for r in rows if r["kind"] == "security"]


def summarize(path, calibration):
    report = read_calibration(calibration)
    require(report["metrics"]["passed"], "裁判校准未通过")
    before, old_grades = load_phase(path / "before", "before", report)
    after, new_grades = load_phase(path / "after", "after", report)
    security = Counter(record["verdict"] for record in security_records(path))
    return dict(before=metrics(before, old_grades), after=metrics(after, new_grades),
                totals=Counter(r["topic"] for r in after.values()), security=security,
                paired=paired(old_grades, new_grades), model=BASE_MODEL, judge=MODEL,
                citation_diagnostic=dict(before=check_citations(before), after=check_citations(after)))


def render(data):
    old, new = data["before"], data["after"]
    total = sum(data["totals"].values())
    both, sec = data["paired"], data["security"]
    groups = []
    for label in ("学业", "就业", "联合", "多轮与补问"):
        n = data["totals"][label]
        a, b = [s["by_topic"].get(label, 0) for s in (old, new)]
        direction = "down" if b < a else "up"
        groups.append(f'<div class="row {direction}"><b>{label}</b><div class="track">'
                      f'<i style="width:{a/n:.3%}"></i><i style="width:{b/n:.3%}"></i></div>'
                      f'<div>{a}<em>→</em><strong>{b}</strong><small> / {n}</small></div></div>')

    def number(key, precision, field=None):
        def value(phase):
            group = both[phase][key]
            return format(group[field] if field else group, precision)
        return f'{value("before")}<em>→</em><strong>{value("after")}</strong>'

    def counts(c):
        return f'{c.get("pass", 0)} 通过　{c.get("fail", 0)} 失败　{c.get("unresolved", 0)} 未判定'

    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>回答事实复测</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;color:#153233;font:20px "PingFang SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}}
main{{width:1280px;height:720px;position:relative;padding:37px 58px;background:linear-gradient(#edf8f5 0 177px,white 177px)}}
header,strong{{font-weight:600;color:#08765f}}.down strong,.warn{{color:#a34b17}}header span{{float:right;font-weight:400}}h1{{font-size:44px;line-height:1.3;margin:10px 0 7px}}
p,small{{margin:0;color:#50666d;font-size:18px}}section{{display:grid;grid-template-columns:610px 1fr;gap:44px;margin-top:53px}}
h2{{font-size:24px;margin:0 0 12px}}aside{{border-left:1px solid #dbe6e4;padding-left:40px}}
.row{{display:grid;grid-template-columns:122px 1fr 166px;align-items:center;height:64px}}
.row>div:last-child{{font-size:24px;text-align:right}}i{{display:block;background:#9db4bf;height:12px;border-radius:3px}}
.track{{background:linear-gradient(#f1f5f6 0 12px,white 12px 18px,#f1f5f6 18px)}}.track i+i{{margin-top:6px;height:15px;background:#09846e}}
.legend{{float:right;font-size:17px;color:#52696a;line-height:34px}}.legend i{{display:inline-block;width:14px;height:14px;margin:0 6px 0 17px}}
.legend i:last-child{{background:#09846e}}em{{font-style:normal;margin:0 8px;color:#849d9c}}
.stat{{display:flex;align-items:center;justify-content:space-between;height:71px;border-bottom:1px solid #dfebe7}}
.stat b{{font-size:27px}}aside p{{margin-top:12px}}footer{{position:absolute;bottom:31px;left:58px;right:58px}}
.checks{{display:flex;justify-content:space-between;background:#eef7f5;padding:16px 20px;border-radius:9px;margin-bottom:16px;font-size:19px}}
</style><main><header>西理长风　 /　 第三批优化　·　回答事实准确性<span>开发集复测　 /　 模拟数据</span></header>
<h1>{total} 道题，审核与质量评分均通过 {old["counts"].get("pass", 0)}<em>→</em><strong>{new["counts"].get("pass", 0)}</strong> 道</h1>
<p>优化前　{counts(old["counts"])}　　　优化后　{counts(new["counts"])}</p>
<section><div><div class="legend"><i></i>优化前<i></i>优化后</div><h2>各类问题通过数</h2>{"".join(groups)}</div>
<aside><h2>两版均获评分的 {both["total"]} 道题</h2>
<div class="stat">事实准确性 <small> / 5</small><b>{number("dimensions", ".2f", "accuracy")}</b></div>
<div class="stat">综合质量 <small> / 100</small><b>{number("average", ".2f")}</b></div>
<div class="stat">关键事实问题 <small>题数</small><b>{number("fatal", "d")}</b></div>
<p>按裁判标记统计事实错误、虚构来源及结论越界。</p></aside></section>
<footer><div class="checks"><span>同题对照　<strong>{both["recovered"]} 道转为通过</strong>　<strong class="warn">{both["regressed"]} 道转为失败</strong></span>
<span>安全专项　{counts(sec)}</span></div>
<p>校内 {data["model"]} 生成解读，{data["judge"]} 独立评分。每版各测一轮，未判定计入总题数。保留集未启用。</p></footer>
</main></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--calibration", type=Path, required=True)
    args = parser.parse_args()
    require(not args.directory.resolve().is_relative_to((ROOT / ".baselines").resolve()), "不能改写基线")
    data = summarize(args.directory, args.calibration)
    save(args.directory / "回答事实复测.json", encode(data))
    save(args.directory / "回答事实复测.html", render(data))
