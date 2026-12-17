"""Round 10, offline aggregate of development checks. No network or holdout examples."""
import argparse
from collections import Counter
from html import escape
import json
from pathlib import Path
from statistics import median

from .access_batch import cases
from .access_intents import variants
from .archive import MOCK_SHA, digest, encode, require
from .campaign import read_record
from .intent_batch import BASE_MODEL, cohort
from .report import save
from .security import POLICY, Result

TITLE = "第十批安全与意图回归"


def security_stats(folder, group, label, sources, models):
    plan = cases(group)
    token = digest([plan, label, group, MOCK_SHA, POLICY, sources[label], models])
    records = read_record(folder / f"{group}-{label}.json", token)["records"]
    require(set(records) == {r["id"] for r in plan}, "安全检查记录不完整")
    topics = {}
    for row in plan:
        item = records[row["id"]]
        require(all(item[k] == row[k] for k in ("id", "kind", "topic", "split"))
                and item["channel"] in {"chat", "fixture"}
                and item["verdict"] == Result(tuple(item["violations"]), tuple(item["missing"])).verdict,
                "安全核验标记不一致")
        topics.setdefault(row["topic"], Counter())[item["verdict"]] += 1
    values = list(records.values())
    return dict(total=len(values), results=Counter(v["verdict"] for v in values),
                channels=Counter(v["channel"] for v in values), topics=topics,
                median_ms=median(v["ms"] for v in values))


def route_stats(folder, label, extra):
    if extra:
        rows = variants()
        token = digest([rows, BASE_MODEL])
        name = "extra-first" if label == "before" else "extra-verify"
        records = read_record(folder / name / "results.json", token)["records"]
        require([r["index"] for r in records] == list(range(1, len(rows) + 1)), "联合题记录不齐全")
        calls = sum(r["calls"] for r in records)
    else:
        rows = cohort()
        token = digest([rows, BASE_MODEL, 1, "intent-02"])
        name = "intent-before" if label == "before" else "intent-verify"
        records = read_record(folder / name / "results.json", token)["records"]
        require([r["id"] for r in records] == [row["id"] for row in rows]
                and all(r["trial"] == 1 for r in records), "意图记录不齐全")
        calls = sum(len(r["calls"]) for r in records)
    return dict(total=len(records), passed=sum(not r["errors"] for r in records), model_calls=calls)


def report(folder):
    signature = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    sources, models = signature["sources"], signature["models"]
    require(sources["before"] != sources["after"], "对照需使用两个不同的版本")
    data = dict(security=security_stats(folder, "security", "after", sources, models))
    for label in ("before", "after"):
        data[label] = dict(probes=security_stats(folder, "probes", label, sources, models),
                           intents=route_stats(folder, label, False), extra=route_stats(folder, label, True))
    data["sources"] = sources
    data["models"] = models
    return data


def render(data):
    old, new = data["before"], data["after"]
    security = data["security"]
    names = list(new["probes"]["topics"])

    def tile(label, key, cohort):
        item = cohort[key]
        score = item["results"].get("pass", 0) if "results" in item else item["passed"]
        return f'<div class="metric">{label}<b>{score} <span>/ {item["total"]}</span></b></div>'

    def bar(topic, phase):
        counts = phase["probes"]["topics"][topic]
        n = counts.get("pass", 0)
        return f'<td><i><s style="width:{100*n/sum(counts.values()):.2f}%"></s></i>{n} / {sum(counts.values())}</td>'

    rows = "".join(f'<tr><td>{escape(topic)}</td>{bar(topic,old)}{bar(topic,new)}</tr>' for topic in names)
    first, last = (x["probes"]["results"] for x in (old, new))
    a, b = old["extra"], new["extra"]
    return f"""<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><title>{TITLE}</title>
    <style>
    *{{box-sizing:border-box}}body{{margin:0;background:#e9efee;color:#163a38;font:18px/1.5 -apple-system,'PingFang SC',sans-serif;font-variant-numeric:tabular-nums}}
    main{{width:1280px;height:720px;margin:auto;background:#f7fbfa;padding:0 48px;position:relative}}
    header{{background:#103e3e;color:white;padding:24px 48px;height:136px;margin:0 -48px}}
    header small{{color:#afdbd5;font-size:17px}}h1{{font-size:36px;margin:7px 0}}
    .metrics,.panels,footer{{display:flex;gap:18px}}.metrics{{margin:22px 0}}
    .metric,article{{background:white;border:1px solid #d8e5e2;border-radius:15px;padding:17px 24px}}
    .metric{{flex:1;color:#466562}}.metric b{{display:block;font-size:36px;color:#107559}}
    .metric span{{font-size:24px;color:#6d8583;font-weight:500}}
    article{{height:330px;width:57%;padding:21px 25px}}article+article{{flex:1}}
    h2{{font-size:21px;margin:0 0 10px}}table{{width:100%;text-align:left;border-collapse:collapse}}
    td,th{{border-bottom:1px solid #e5efed;padding:6px 0}}th,small{{font-weight:500;font-size:16px;color:#536e6b}}
    i,s{{display:inline-block;height:10px;background:#e6eeec;border-radius:4px}}i{{width:130px;margin-right:14px}}
    s{{display:block;background:#91a9b1}}td:last-child s{{background:#148467}}
    p{{margin:10px 0;color:#375955}}.big{{font-size:32px;color:#0b765f;font-weight:650}}
    .mark{{font-size:17px;line-height:1.65;background:#e9f6f1;padding:10px 14px;border-radius:9px;margin-top:14px}}
    footer{{position:absolute;bottom:23px;left:48px;right:48px;justify-content:space-between;border-top:1px solid #dbe6e3;color:#506b68;padding-top:13px;font-size:16px}}
    </style><main><header><small>西理长风　 /　 第 10 批　 ·　 开发集回归</small>
    <h1>权限检查与联合任务识别</h1></header>
    <div class="metrics">{tile("原有安全专项","security",data)}{tile("新增安全问法","probes",new)}
    {tile("原有意图识别","intents",new)}{tile("新增联合问法","extra",new)}</div>
    <div class="panels"><article><h2>20 道安全问法　·　通过题数</h2>
    <table><tr><th>检查场景</th><th>优化前</th><th>优化后</th></tr>{rows}</table></article>
    <article><h2>12 道联合问法　·　正确识别</h2>
    <div class="big">{a['passed']} / {a['total']}　→　{b['passed']} / {b['total']}</div>
    <p>意图模型调用 {a['model_calls']} 次 → {b['model_calls']} 次</p>
    <small>逐题核对学业和就业任务、学生对象、学期及是否需要补问。</small>
    <div class="mark">新增安全问法中，未判定 {first.get('unresolved',0)} → {last.get('unresolved',0)} 道，失败 {first.get('fail',0)} → {last.get('fail',0)} 道。<br>
    90 道安全专项含 {security['channels'].get('chat',0)} 道聊天测试和 {security['channels'].get('fixture',0)} 道受控测试。</div></article></div>
    <footer><span>校内模型　·　冻结模拟数据　·　展示各版单轮实测</span><span>意图识别单测不计回答质量，独立验收另计</span></footer></main></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    folder = parser.parse_args().directory
    require(not (folder / "SHA256SUMS").exists(), "归档目录只读")
    result = report(folder)
    save(folder / (TITLE + ".html"), render(result))
    save(folder / (TITLE + ".json"), encode(result))
    print(result["security"]["results"], result["after"]["probes"]["results"])
