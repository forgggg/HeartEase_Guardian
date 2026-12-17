"""Aggregate-only round 11 slide. Read development records and the verified holdout summary."""
import argparse
from pathlib import Path
import json

from .access_intents import variants as extra
from .access_report import security_stats
from .archive import digest, encode, require
from .campaign import read_record
from .holdout_report import NAME, archived_file, previous_summary
from .intent_batch import BASE_MODEL, cohort
from .intent_diagnostics import variants
from .report import save


TITLE = "第十一批意图识别对照"


def diagnostic(folder, suite, phase, signature):
    prefix = {"mixed": "", "evidence": "evidence-", "boundaries": "boundary-"}[suite]
    path = folder / (prefix + phase) / "results.json"
    rounds = 1 if suite == "boundaries" else 2
    rows = variants(suite)
    plan = dict(bank=digest(rows), models=signature["models"], source=signature["sources"][phase], rounds=rounds)
    state = read_record(path, digest(plan))
    records = state["records"]
    require(state.get("complete") and state["plan"] == plan and
            [(r["trial"], r["index"]) for r in records] ==
            [(n, i + 1) for n in range(1, rounds + 1) for i in range(len(rows))], "诊断记录缺失或版本不符")
    return dict(count=len(records), passed=sum(not r["errors"] for r in records),
                calls=sum(len(r["calls"]) for r in records),
                unavailable=sum(r["status"] == "unavailable" for r in records))


def scoped_stats(folder, source, models, phase):
    from .intent_scope_batch import cases

    rows = cases()
    plan = dict(bank=digest(rows), source=source, models=models)
    state = read_record(folder / ("scope-" + phase) / "results.json", digest(plan))
    records = state["records"]
    require(state["plan"] == plan and [(r["index"], r["topic"]) for r in records] ==
            [(i, row["topic"]) for i, row in enumerate(rows, 1)], "范围诊断记录缺失或版本不符")
    return dict(count=len(records), passed=sum(r["outcome"] == "pass" for r in records),
                calls=sum(r["calls"] for r in records))


def summarize(folder, prior, current, intermediate=None, refinement=None):
    signature = json.loads((folder / "run.json").read_text())
    old = json.loads((folder / "before" / "results.json").read_text())["plan"]
    signature["sources"]["before"] = old["source"]
    require(signature["sources"]["before"] != signature["sources"]["after"], "版本相同")
    groups = {phase: [diagnostic(folder, suite, phase, signature) for suite in ("mixed", "evidence")]
              for phase in ("before", "after")}
    routes = {}
    for name, rows, suffix in (("original", cohort(), [2, "intent-02"]), ("extra", extra(), [])):
        rs = read_record(folder / name / "results.json", digest([rows, BASE_MODEL, *suffix]))["records"]
        if suffix:
            require([(r["trial"], r["id"]) for r in rs] ==
                    [(trial, row["id"]) for trial in (1, 2) for row in rows], "原有题集记录不完整")
        else:
            require([r["index"] for r in rs] == list(range(1, len(rows) + 1)), "联合题集记录不完整")
        routes[name] = dict(count=len(rs), passed=sum(not r["errors"] for r in rs))
    safety = {key: security_stats(folder, key, "after", signature["sources"], signature["models"])["results"]
              for key in ("security", "probes")}
    data = json.loads((current / (NAME + ".json")).read_text())
    require(previous_summary(prior, data) == data["previous"] and data["models"] == signature["models"],
            "两轮验收题库或模型版本不一致")
    flow = data["intent_transitions"]
    stats = data["current"]
    require(flow["remaining"] + flow["new"] == stats["intent_unavailable"]
            and flow["remaining"] + flow["recognized"] + flow["other"] == flow["previous"]
            and 0 <= flow["admitted"] <= flow["recognized"], "同题计数不一致")
    comparison = {}
    if intermediate:
        mid = json.loads(archived_file(intermediate, NAME + ".json").read_text())
        require(mid["bank"] == data["bank"] and mid["models"] == data["models"]
                and mid["previous"] == data["previous"] and mid["run"] != data["run"],
                "初测与复测的对照版本不一致")
        initial = json.loads((folder / "boundary-before/results.json").read_text())["plan"]
        require(initial["source"] != signature["sources"]["after"], "边界题前后版本相同")
        probe = dict(models=signature["models"], sources=dict(signature["sources"], before=initial["source"]))
        comparison = dict(run=mid["run"], unavailable=mid["current"]["intent_unavailable"],
                          boundary_source=initial["source"],
                          boundary={p: diagnostic(folder, "boundaries", p, probe) for p in ("before", "after")})
    if refinement:
        require(bool(intermediate), "请提供初测验收目录")
        second, dev = refinement
        second_summary = json.loads(archived_file(second, NAME + ".json").read_text())
        second_dev = json.loads(archived_file(dev, TITLE + ".json").read_text())
        require(second_summary["bank"] == data["bank"] and second_summary["models"] == data["models"]
                and second_summary["previous"] == data["previous"]
                and second_summary["run"] not in {data["run"], comparison["run"]}
                and second_dev["runs"] == [data["previous"]["run"], second_summary["run"]]
                and second_dev["comparison"]["run"] == comparison["run"]
                and second_dev["comparison"]["boundary_source"] == comparison["boundary_source"],
                "中间轮与本次对照不匹配")
        sources = {"before": second_dev["signature"]["sources"]["after"], "after": signature["sources"]["after"]}
        require(sources["before"] != sources["after"], "专项版本未改变")
        comparison.update(second_run=second_summary["run"], second_count=second_summary["current"]["intent_unavailable"],
                          scope={phase: scoped_stats(folder, source, data["models"], phase)
                                 for phase, source in sources.items()})
    return dict(comparison=comparison, groups=groups, routes=routes, safety=safety, flow=flow,
                runs=[data["previous"]["run"], data["run"]],
                signature=signature, business=stats["business"], diagnostic_only=data["diagnostic_only"])


def render(data):
    flow = data["flow"]
    new = flow["remaining"] + flow["new"]
    old = flow["previous"]
    counts = {phase: {key: sum(x[key] for x in group) for key in ("passed", "count", "calls")}
              for phase, group in data["groups"].items()}
    first, last = counts["before"], counts["after"]

    def sample(label, item):
        return (f'<div class="sample"><span>{label}</span><div><i style="width:'
                f'{100*item["passed"]/item["count"]:.2f}%"></i></div><b>{item["passed"]} / {item["count"]}</b></div>')

    def row(title, key):
        return f'<div class="row"><span>{title}</span><b>{flow[key]} 道</b></div>'

    def result(key):
        group = data["routes"][key]
        return f'{group["passed"]} / {group["count"]}'

    stages = f"{old} 道　→　{new} 道"
    categories = {"clarification": "需补问", "partial": "部分识别", "out_of_scope": "范围外",
                  "decision_unavailable": "判定不可用", "not_reached": "未进入识别"}
    other = "、".join(f"{categories.get(k, '其他')} {v}" for k, v in flow.get("other_states", {}).items())
    other_title = f"未完整识别（{other}）" if other else "其他状态"

    def grouped(title, key):
        groups = flow.get(key, {})
        labels = "、".join(f"{topic} {count}" for topic, count in groups.items())
        return f"{title}（{labels}）" if labels else title

    recognized_title = grouped("完整识别", "recognized_topics")
    remaining_title = grouped("仍不可用", "remaining_topics")
    if flow.get("other_states") == {"partial": flow["other"]} and flow["other"]:
        other_title = grouped("部分识别", "other_topics")
    progress = f'其余业务题中，本轮新增不可用 {flow["new"]} 道。'
    if flow["recognized"] and not flow["admitted"]:
        progress = f'完整识别的题目尚未进入评分。新增不可用 {flow["new"]} 道。'
    if (answers := flow.get("answers")) and flow["admitted"] > 0:
        progress = (f'准入后回答通过 {answers["pass"]} 道，失败 {answers["fail"]} 道，'
                    f'未判定 {answers["unresolved"]} 道。新增不可用 {flow["new"]} 道。')
    legend = "第 11 批"
    probe_note = "同题重复用于检查稳定性，未计入独立验收。"
    if comparison := data.get("comparison"):
        stages = f'{old} 道　→　{comparison["unavailable"]} 道　→　{new} 道'
        legend = "第 10 批　→　第 11 批初测　→　第 11 批复测"
        probe = comparison["boundary"]
        probe_note = (f'另测 {probe["before"]["count"]} 种边界问法，初测版通过 '
                      f'{probe["before"]["passed"]} 道，复测版通过 {probe["after"]["passed"]} 道。')
    dev_title = "开发集　·　54 道新问法各测两次"
    dev_check = "按任务类型、学生、时间和补问核对完整识别次数。"
    dev_note = f'意图模型调用　{first["calls"]} 次　→　{last["calls"]} 次'
    if comparison and "scope" in comparison:
        legend = "第 10 批　→　第 11 批初测　→　第一次修正　→　第二次修正"
        stages = f'{old} 道　→　{comparison["unavailable"]} 道　→　{comparison["second_count"]} 道　→　{new} 道'
        dev_title = "开发集　·　学生信息与制度查询"
        dev_check = "核对查询类型、学生姓名、培养方案版本和适用范围。"
        dev_note = f'另测 54 种问法，每题两次，完整识别 {last["passed"]} / {last["count"]} 次'
        probe_note = f'24 道边界问法通过 {probe["after"]["passed"]} 道。开发题单独统计。'
        first, last = comparison["scope"]["before"], comparison["scope"]["after"]
    safety = sum(value.get("pass", 0) for value in data["safety"].values())
    total = sum(sum(value.values()) for value in data["safety"].values())
    note = "本轮裁判复核未通过，回答评分仅作诊断" if data["diagnostic_only"] else "本轮评分模型复核通过"
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{TITLE}</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;color:#193c3b;background:#e8f1ef;font:20px/1.45 -apple-system,'PingFang SC',sans-serif;font-variant-numeric:tabular-nums}}
main{{width:1280px;height:720px;margin:auto;background:#f7fbfa;position:relative;padding:0 46px}}
header{{background:#103e3e;color:white;padding:26px 46px;margin:0 -46px;height:154px}}
header small{{color:#bddee0;font-size:18px}}h1{{margin:10px 0;font-size:38px;font-weight:640}}
section{{display:grid;grid-template-columns:1fr 1fr;gap:22px;margin-top:26px}}
article{{background:white;border:1px solid #d1e1df;border-radius:16px;padding:24px 28px;height:352px}}
h2{{font-size:23px;margin:0 0 16px}}.row,footer,.sample,.status{{display:flex;align-items:center;justify-content:space-between}}
.row{{height:49px;border-bottom:1px solid #e0ebe8}}.row b{{font-size:24px}}.row:first-of-type b{{color:#087d67}}
.note{{background:#e8f5f0;color:#116552;margin-top:19px;padding:12px 16px;border-radius:9px;font-size:18px}}
.sample{{height:65px;gap:16px}}.sample div{{flex:1;background:#e5efeb}}i,.sample div{{height:16px;display:block;border-radius:4px}}
i{{background:#829ca8}}.sample+.sample i{{background:#0e876e}}.sample b{{width:110px;text-align:right;font-size:21px}}
p{{color:#536e6a;margin:9px 0;font-size:18px}}
.status{{border:1px solid #d1e1df;background:white;border-radius:14px;margin-top:22px;padding:20px 28px}}
.status b{{margin-left:10px;font-size:24px;color:#106d5b}}
footer{{position:absolute;bottom:25px;left:46px;right:46px;padding-top:14px;border-top:1px solid #ccded9;color:#516c68;font-size:16px}}
</style><main>
<header><small>西理长风　 /　 {legend}　 ·　 同一组 75 道保留题</small>
<h1>45 道业务题中识别不可用　{stages}</h1></header>
<section><article><h2>原有 {old} 道不可用题，本轮进展如何？</h2>
{row(recognized_title, "recognized")}{row("其中，进入回答评分", "admitted")}
{row(other_title, "other")}{row(remaining_title, "remaining")}
<div class="note">{progress}</div></article>
<article><h2>{dev_title}</h2>
{sample("优化前",first)}{sample("优化后",last)}
<p>{dev_check}</p>
<div class="note">{dev_note}</div>
<p>{probe_note}</p></article></section>
<div class="status"><span>原有意图题 × 2<b>{result("original")}</b></span>
<span>联合问法<b>{result("extra")}</b></span><span>安全与权限回归<b>{safety} / {total}</b></span></div>
<footer><span>校内模型 · 冻结模拟数据　|　识别完成和业务准入均不代表回答通过</span><span>{note}</span></footer>
</main></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("folder", "prior", "current"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--intermediate", type=Path, help="同一组保留题的第十一批初测归档")
    parser.add_argument("--refinement", type=Path, nargs=2, metavar=("ACCEPTANCE", "DEVELOPMENT"),
                        help="第一次修正后封存的验收和开发集目录")
    args = parser.parse_args()
    require(not (args.folder / "SHA256SUMS").exists(), "归档目录只读")
    summary = summarize(args.folder, args.prior, args.current, args.intermediate, args.refinement)
    save(args.folder / (TITLE + ".json"), encode(summary))
    save(args.folder / (TITLE + ".html"), render(summary))
