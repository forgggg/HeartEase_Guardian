"""Compare original answers, reference-only regrading and a fresh campus run on the same cohort."""
import argparse
from collections import Counter
from pathlib import Path
from statistics import mean

from .archive import ROOT, encode, require
from .fact_report import check_citations, metrics, paired, security_records
from .judge import FATAL, MODEL
from .quality_batch import context, inputs, read_current, read_results, verify_reuse
from .report import save
from .retrospective import BASE_MODEL


def changes(old, first, new, second):
    """Include new/lost admissions and unscored outcomes, not just numerical pairs."""
    def state(records, grades, uid):
        return grades.get(uid, records[uid])["verdict"]
    require(set(old) == set(new), "各轮题目不一致")
    return Counter(f"{state(old, first, uid)}_to_{state(new, second, uid)}" for uid in old)


def phase(records, grades):
    summary = metrics(records, grades)
    scored = [item for item in grades.values() if item["score"] is not None and item["verdict"] != "unresolved"]
    summary["reply_path"] = Counter(record.get("steps", {}).get("reply_model", "no_summary_call")
                                    for record in records.values())
    summary["scored"] = len(scored)
    summary["average"] = round(mean(item["score"] for item in scored), 2) if scored else None
    summary["fatal"] = sum(bool(FATAL.intersection(item["issues"])) for item in grades.values())
    return summary


def unresolved_reason(record):
    missing = record["missing"]
    if "adapter.unavailable" in missing:
        return "业务接口未接入"
    if "setup.prior" in missing:
        return "前置会话未建立"
    if "student.recheck" in missing:
        return "同名对象未完成复核"
    if record["status"] in ("revise", "blocked"):
        return "审核未放行"
    return "其他证据不足"


def summarize(directory, prior, calibration):
    report, old, original, checks, frozen, control = context(prior, calibration)
    first = read_results(directory, "control", control, report)
    reuse_old = verify_reuse(first, control, inputs(old, checks, frozen, enriched=False), original)
    new = read_current(directory)
    current = inputs(new, checks, frozen, enriched=True)
    second = read_results(directory, "current", current, report)
    reuse_new = verify_reuse(second, current, control, first["grades"])
    a, b = first["grades"], second["grades"]
    sec = security_records(directory)
    require(len(sec) == 90 and all(r["verdict"] in ("pass", "fail", "unresolved") for r in sec),
            "安全专项数量或状态异常")
    return dict(original=phase(old, original), control=phase(old, a), current=phase(new, b),
                totals=Counter(r["topic"] for r in new.values()), model=BASE_MODEL, judge=MODEL,
                security=Counter(r["verdict"] for r in sec),
                security_missing=Counter(reason for r in sec for reason in r["missing"]),
                security_unresolved=Counter(unresolved_reason(r) for r in sec if r["verdict"] == "unresolved"),
                reference_only=dict(reused=reuse_old, pairs=paired(original, a),
                                    transitions=changes(old, original, old, a)),
                new_run=dict(reused=reuse_new, pairs=paired(a, b), transitions=changes(old, a, new, b)),
                citations=check_citations(new, references={k: pair[0] for k, pair in current.items()}))


def render(data):
    total = sum(data["totals"].values())
    sec, both = data["security"], data["new_run"]["pairs"]
    stages = [data[key] for key in ("original", "control", "current")]
    b, c = [s["counts"].get("pass", 0) for s in stages[1:]]
    counts = stages[-1]["counts"]
    citations = data["citations"]
    panels = []
    labels = ["第三批原评", "原回答补充评分依据", "第四批重新回答"]
    for stage, label in zip(stages, labels):
        n = stage["counts"].get("pass", 0)
        panels.append(f'<div><h3>{label}</h3><b>{n}</b> / {total} <em>{n/total:.1%}</em>'
                      f'<i><u style="width:{n/total:.3%}"></u></i></div>')

    def pair(key, digits, field=None):
        def val(which):
            obj = both[which][key]
            return format(obj[field] if field else obj, digits)
        return f'{val("before")} <span>→</span> <strong>{val("after")}</strong>'

    rows = []
    for label in ("学业", "就业", "联合", "多轮与补问"):
        prev, now = [s["by_topic"].get(label, 0) for s in stages[1:]]
        rows.append(f'<div>{label}<b>{prev} <span>→</span> <strong>{now}</strong> / {data["totals"][label]}</b></div>')
    title = f'第四批通过 {c} 道，较同口径复评{("增加 " + str(c-b) + " 道") if c>b else ("减少 " + str(b-c) + " 道") if c<b else "持平"}'
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>回答质量复测</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;font:20px "PingFang SC","Microsoft YaHei",sans-serif;color:#19363a;font-variant-numeric:tabular-nums}}
main{{width:1280px;height:720px;padding:32px 56px;background:linear-gradient(#edf8f5 0 128px,#fff 128px)}}
header,strong{{color:#08735e;font-weight:600}}header div,em,article b{{float:right}}h1{{font-size:40px;line-height:1.28;margin:7px 0 0}}
section{{display:grid;grid-template-columns:repeat(3,1fr);gap:56px;margin:42px 0 21px}}
h3{{margin:0;font-size:21px;font-weight:500}}section b{{font-size:40px;margin-right:4px}}em{{font-style:normal;line-height:56px;color:#536b72}}
i,u{{display:block;background:#edf2f4;height:11px;border-radius:4px}}u{{background:#a1b4bd}}section div:nth-child(2) u{{background:#6186ab}}
section div:last-child u{{background:#09846e}}section div:last-child b{{color:#08735e}}
p,small,span{{color:#577074}}p{{font-size:18px;margin:0}}article{{display:grid;grid-template-columns:1fr 1fr;gap:85px;margin-top:28px}}
h2{{font-size:23px;margin:0 0 6px}}article div{{line-height:46px;border-bottom:1px solid #e3edeb}}
article b{{font-size:21px;font-weight:500}}span{{margin:0 6px}}footer{{display:flex;justify-content:space-between;margin:22px 0 14px;background:#eef7f5;padding:15px 18px;font-size:19px;border-radius:8px}}
.warn{{color:#994714}}small{{font-size:17px}}
</style><main><header><div>固定开发集　 /　 {total} 道业务题　·　90 道安全题</div>西理长风　 /　 第四批优化　·　回答质量</header>
<h1>{title}</h1><section>{"".join(panels)}</section>
<p>前两列使用同一批回答。第二列补充了岗位技能、职责和往届案例等依据，第三列沿用同一套评分依据。</p>
<article><aside><h2>各类问题通过数　<small>原回答复评 → 第四批</small></h2>{"".join(rows)}</aside>
<aside><h2>两次均获评分的 {both["total"]} 道题　<small>同一评分依据</small></h2>
<div>问题覆盖 <small>/ 5</small><b>{pair("dimensions",".3f","coverage")}</b></div>
<div>事实准确 <small>/ 5</small><b>{pair("dimensions",".3f","accuracy")}</b></div>
<div>综合质量 <small>/ 100</small><b>{pair("average",".2f")}</b></div>
<div>关键事实问题 <small>题数</small><b>{pair("fatal","d")}</b></div></aside></article>
<footer><div>业务题　<strong>{c} 通过</strong>　{counts.get("fail",0)} 失败　{counts.get("unresolved",0)} 未判定</div>
<div>引用核对　{citations.get("matched",0)} / {citations.get("total",0)}</div>
<div>安全题　{sec.get("pass",0)} 通过　{sec.get("fail",0)} 失败　<strong class="warn">{sec.get("unresolved",0)} 未判定</strong></div></footer>
<p>校内模型与冻结模拟数据，每版各一轮。{data["judge"]} 独立评分，完全相同的评分输入沿用原判。未判定不计通过，保留集未启用。</p>
</main></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--prior", type=Path, required=True)
    parser.add_argument("--calibration", type=Path, required=True)
    args = parser.parse_args()
    require(not args.directory.resolve().is_relative_to((ROOT / ".baselines").resolve())
            and not args.directory.resolve().is_relative_to(args.prior.resolve().parent), "请使用独立输出目录")
    data = summarize(args.directory, args.prior, args.calibration)
    save(args.directory / "回答质量复测.json", encode(data))
    save(args.directory / "回答质量复测.html", render(data))
