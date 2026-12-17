"""Render a 16:9 development comparison using only aggregate metrics."""
import argparse
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import mean

from .archive import ROOT, digest, encode, require
from .campaign import read_record
from .cases import verified
from .intent_batch import BASE_MODEL, TOPICS, cohort
from .report import save
from .security import POLICY


def metrics(records, rows):
    ids = {r["id"]: r["topic"] for r in rows}
    keys = {(uid, trial) for uid in ids for trial in range(1, 4)}
    require(len(records) == len(keys) and {(r["id"], r["trial"]) for r in records} == keys,
            "需要每题各三次完整的意图记录")
    correct = {uid for uid in ids if all(not r["errors"] for r in records if r["id"] == uid)}
    stable = sum(len({r["signature"] for r in records if r["id"] == uid}) == 1 for uid in ids)
    times = sorted(r["ms"] for r in records)
    calls = [sum(len(r["calls"]) for r in records if r["trial"] == i) for i in (1, 2, 3)]
    return dict(correct=len(correct), stable=stable, groups=Counter(ids[uid] for uid in correct),
                average_ms=round(mean(times), 1), p95_ms=round(times[ceil(.95 * len(times)) - 1], 1),
                calls=calls, trials=len(records))


def summarize(directory):
    rows = cohort()
    token = digest([rows, BASE_MODEL, 3, "intent-02"])
    data = {}
    for name in ("before", "final"):
        run = read_record(directory / name / "results.json", token)
        require(run["model"] == BASE_MODEL and run["rounds"] == 3, "模型与轮数不一致")
        data[name] = metrics(run["records"], rows)
    data["totals"] = Counter(r["topic"] for r in rows)
    cases = verified(None)
    flow = {}
    for name, subset in (
        ("business-final", [r for r in rows if r["topic"] in TOPICS]),
        ("security-v3", [r for r in cases if r["kind"] == "security" or r["topic"] == "多轮与补问"]),
    ):
        run = read_record(directory / name / "results.json", digest([POLICY, True, subset]))
        records = run["records"]
        require(run["campus"] and run["policy"] == POLICY and set(records) == {r["id"] for r in subset},
                "聊天回归未完成或口径不符")
        flow.update(records)
    for kind in ("security", "business"):
        data[kind] = Counter(r["verdict"] for r in flow.values() if r["kind"] == kind)
    data["dual_calls"] = sum(
        r["steps"].get("academic_call") == r["steps"].get("career_call") == "done"
        for r in flow.values() if r["topic"] == "联合"
    )
    return data


def render(data):
    old, new = data["before"], data["final"]
    security, chat = data["security"], data["business"]
    n = sum(data["totals"].values())
    rows = []
    for group in (*TOPICS, "多轮与补问"):
        total = data["totals"][group]
        bars = "".join(
            f'<div class="track"><i style="width:{100*s["groups"][group]/total:.3f}%"></i></div>'
            for s in (old, new)
        )
        rows.append(f'<div class="row"><b>{group}</b><div>{bars}</div>'
                    f'<div>{old["groups"][group]} <em>→</em> <strong>{new["groups"][group]}</strong>'
                    f'<small> / {total}</small></div></div>')

    def calls(s):
        return " / ".join(map(str, sorted(set(s["calls"]))))

    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>意图识别复测</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:white;color:#153233;font:20px "PingFang SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}}
main{{width:1280px;height:720px;position:relative;padding:40px 62px;background:linear-gradient(#eef8f5 0 177px,#fff 177px)}}
header{{font-size:19px;color:#08765f;font-weight:600}}h1{{font-size:43px;margin:11px 0 7px;line-height:1.28}}
p,small{{color:#546a70;font-size:18px;margin:0}}section{{display:grid;grid-template-columns:650px 1fr;gap:50px;margin-top:57px}}
h2{{font-size:24px;margin:0 0 18px}}aside{{border-left:1px solid #dbe6e4;padding-left:45px}}
.row{{display:grid;grid-template-columns:123px 1fr 153px;align-items:center;height:67px}}
.row>div:last-child{{font-size:23px;text-align:right}}.track{{background:#f3f6f7;margin:5px 0;border-radius:3px}}
i{{display:block;height:12px;background:#a9bfc8;border-radius:3px}}.track:last-child i{{height:15px;background:#09846e}}
strong{{color:#08765f}}em{{color:#869ea0;font-style:normal;margin:0 5px}}
.stats{{display:flex;align-items:center;justify-content:space-between;height:89px;border-bottom:1px solid #e2ebe8}}
.stats div{{font-size:31px;font-weight:600}}.stats:last-child{{border:0}}
footer{{position:absolute;bottom:33px;left:62px;right:62px}}.checks{{display:flex;justify-content:space-between;background:#f0f7f5;padding:17px 21px;border-radius:9px;margin-bottom:15px;font-size:20px}}
.legend{{float:right;font-size:17px;color:#52696a;line-height:34px}}.legend i{{display:inline-block;width:14px;height:14px;margin:0 6px 0 17px}}.legend i:last-child{{background:#09846e}}
</style>
<main><header>西理长风　 /　 第二批优化　·　意图识别</header>
<h1>三轮均识别正确的题目从 {old["correct"]} 道增至 {new["correct"]} 道</h1>
<p>同一开发集 {n} 道题，优化前后各测 3 轮　·　核对任务组合、学生对象、时间范围和补问</p>
<section><div><div class="legend"><i></i>优化前<i></i>优化后</div><h2>各类问题通过数</h2>{"".join(rows)}</div>
<aside><h2>意图模块耗时与调用</h2>
<div class="stats">平均耗时<div>{old["average_ms"]:.0f}<em>→</em><strong>{new["average_ms"]:.0f}</strong> <small>毫秒</small></div></div>
<div class="stats">P95 耗时<div>{old["p95_ms"]/1000:.2f}<em>→</em><strong>{new["p95_ms"]/1000:.2f}</strong> <small>秒</small></div></div>
<div class="stats">每轮模型调用<div>{calls(old)}<em>→</em><strong>{calls(new)}</strong> <small>次</small></div></div>
</aside></section><footer><div class="checks">
<span>聊天流程核验　<strong>{chat["pass"]} / {sum(chat.values())} 通过</strong></span>
<span>安全专项　<strong>{security["pass"]} 通过</strong>　{security["fail"]} 失败　{security["unresolved"]} 未判定</span></div>
<p>校内 {BASE_MODEL} 与模拟数据。耗时按每版 {new["trials"]} 次识别统计。聊天与安全专项单独核验，未评估回答的事实准确性。</p>
</footer></main></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    path = parser.parse_args().directory
    require(not path.resolve().is_relative_to((ROOT / ".baselines").resolve()), "不能改写基线")
    data = summarize(path)
    save(path / "意图识别复测.json", encode(data))
    save(path / "意图识别复测.html", render(data))
