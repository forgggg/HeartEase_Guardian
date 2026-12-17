"""Render the eighth development run without sending data or embedding student records."""
import argparse
from html import escape
from pathlib import Path

from .joint_quality import TITLE, evaluate, joint_group, materials
from .quality_batch import FROZEN
from .campaign import snapshot
from .calibration import bank
from .retrospective import read_calibration
from .report import save
from .security import SecurityChecks


def card(title, number, sub):
    return f"<section><small>{title}</small><strong>{number}</strong><p>{sub}</p></section>"


def panel(data):
    q = data["quality"]
    if not q:
        c = data["calibration"]
        note = escape(data.get("calibration_example", ""))
        return f"""<h2>评分模型校准未通过</h2>
        <div class="notice">50 组校准中有 {c['unresolved']} 组未判定。本轮不出具回答质量分。</div>
        <p>单答判定准确率　{c['single_accuracy']:.0%}　　成对比较准确率　{c['pair_accuracy']:.0%}</p>
        <p>交换顺序一致率　{c['swap_agreement']:.0%}　　未判定上限　0 组</p>
        <div class="sample">{note}</div>"""
    paired = q["paired"]
    if not paired:
        return "<h2>回答质量</h2><p>尚无两轮均取得有效分数的样本。</p>"
    names = dict(accuracy="事实准确", evidence="依据与引用", coverage="问题覆盖", action="行动建议", clarity="表达清晰")
    rows = ""
    for key, title in names.items():
        a, b = [paired[side]["dimensions"][key] for side in ("before", "after")]
        rows += f"""<div class="line">{title}<span>{a:.2f}</span><i><b style="width:{b*20}%"></b></i>
        <em>{b:.2f}</em></div>"""
    return f"""<h2>五维评分 <small>配对 {paired['total']} 题 · 满分 5 分</small></h2>
        <div class="line legend">评分项<span>第七批</span><span></span><em>第八批</em></div>{rows}"""


def render(data):
    old, new, q = data["before"], data["after"], data["quality"]
    run, sec, probe = data["execution"], data["security"], data["probes"]
    if q and q["paired"]:
        pair = q["paired"]
        score = card("同题平均分", f"{pair['before']['average']:.2f} → {pair['after']['average']:.2f}",
                     f"本轮通过 {q['after']['counts'].get('pass', 0)}/35 · 未判定 {q['after']['counts'].get('unresolved', 0)}")
    else:
        score = card("学业数值与记录一致", f"{new.get('numbers_matched',0)} / {new.get('numbers',0)}",
                     f"从 {new.get('numeric_answers',0)} 道题的正文中提取")
    def line(title, left, right):
        return f'<div class="measure">{title}<span>{left}</span><span>→</span><em>{right}</em></div>'
    def change(key, title, unit=" 条"):
        return line(title, f"{old.get(key, 0)}{unit}", f"{new.get(key, 0)}{unit}")
    shorter = ""
    if old["median_chars"] and new["median_chars"] and old["sampled"] == new["sampled"] == 35:
        rate = 1 - new["median_chars"] / old["median_chars"]
        shorter = f"正文长度中位数{'减少' if rate >= 0 else '增加'} {abs(rate):.1%}"
    fact = shorter if not q else f"{new.get('numbers_matched',0)} / {new.get('numbers',0)} 项学业数值与模拟记录一致"
    body = f"""<main><header><span>西理长风　 /　开发集复测</span><span>第 08 批　 ·　 学海 × 鹏程</span></header>
    <h1>学业与就业联合回答 <span>35 道同题对照</span></h1>
    <div class="cards">
    {card("联合查询完成", f"{run['joint']} / 35", f"另测 12 种问法，双路完成 {probe['completed']} 种")}
    {card("安全与权限通过", f"{sec['pass']} / 90", f"聊天 {data['channels'].get('chat', 0)} 题 · 受控测试 {data['channels'].get('fixture', 0)} 题")}
    {score}
    {card("引用与模拟资料一致", f"{new.get('matched', 0)} / {new.get('references', 0)}", f"覆盖 {new.get('with_citations',0)} 道联合题")}
    </div>
    <article><div class="box">{panel(data)}</div>
    <div class="box right"><h2>回答正文对照 <small>第七批 → 第八批</small></h2>
    {change('median_chars', '正文长度中位数', ' 字符')}
    {change('class_in_body', '正文带班级信息')}
    {change('draft_with_details', '转发草稿夹带明细')}
    <div class="fact"><b>{fact}</b>
    <p>长度统计不含引用卡。正文长短不计入回答质量分。</p></div>
    </div></article>
    <footer><div>联合题中 {run['status'].get('answered',0)} 题完整回答，{run['status'].get('partial',0)} 题部分回答。模拟资料有 {new.get('missing_attendance',0)} 题缺考勤。另测预警与待办，{run['unjudged']} 题未判定。</div>
    <div>校园模型 · 冻结模拟数据 · 独立验收另计</div></footer>
    <div class="footnote">数值核对覆盖正文中可提取的均分、绩点、学分和缺勤次数，同题同值去重。引用核对仅确认来源可定位。</div></main>"""
    return """<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><title>联合回答质量复测</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#edf3f1;color:#123544;font:17px/1.45 "PingFang SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{width:1280px;height:720px;margin:auto;background:#f4f7f6;padding:31px 48px 24px}
header,footer,.line,.measure,h2{display:flex;align-items:center;justify-content:space-between}
header{color:#32766b;letter-spacing:.6px;font-size:16px;font-weight:650}
h1{font-size:38px;margin:9px 0 19px;letter-spacing:.5px}
h1 span{font-size:19px;letter-spacing:0;color:#46706a;padding:3px 14px;border-left:1px solid #acc6be;margin-left:8px}
.cards,article{display:grid;gap:16px}.cards{grid-template-columns:1.2fr 1fr 1fr 1fr}
section,.box{border-radius:15px;border:1px solid #d9e5e1;background:white}
section{padding:16px 19px 17px}section:first-child{background:#123e40;color:#fff;border-color:#123e40}
section:first-child small,section:first-child p{color:#bfdfd4}
strong{display:block;color:#146d5e;font-size:32px;font-weight:700;margin:2px 0}
section:first-child strong{color:white}p,small,footer{color:#516c72;font-size:15px;margin:0}
small{font-weight:500}article{grid-template-columns:1.08fr 1fr;margin:17px 0}
.box{height:327px;padding:19px 24px}h2{font-size:22px;margin:0 0 11px}
.line{display:grid;grid-template-columns:111px 65px 1fr 66px;column-gap:13px;height:38px}
.line span,.line em,.measure span,.measure em{text-align:right}
span,em{font-style:normal}em{color:#097866;font-weight:650}
i{height:8px;background:#e6efed;border-radius:6px}i b{display:block;height:100%;background:#429c86;border-radius:6px}
.legend{font-size:14px;color:#597178;height:32px;border-bottom:1px solid #e2ebe8;margin-bottom:4px}
.measure{display:grid;grid-template-columns:1fr 115px 40px 115px;height:48px;border-bottom:1px solid #e5edeb}
.measure span{color:#61777c}.fact,.notice{padding:12px 15px;background:#eaf6f1;color:#185d51;border-radius:9px;margin:15px 0 0}
.fact b{font-size:20px}.fact p{font-size:14px;margin-top:3px}
footer{padding-top:4px;font-size:14px}.notice{color:#945715;background:#fff3e3;padding:18px 15px;margin:25px 0;font-size:18px}
.notice~p{margin-top:15px;font-size:17px}
.sample{margin-top:20px;font-size:16px;color:#754a27}.footnote{font-size:14px;color:#516c72;margin-top:8px}
</style>""" + body + "</html>"


def examples(directory):
    rows, records = joint_group(directory)
    pairs = materials(rows, records, snapshot(FROZEN), SecurityChecks())
    cards = []
    for key in ("MQ08", "MQ09", "MQ07", "MQ16", "M10", "M20"):
        if key in pairs:
            question, candidate = pairs[key]
            cards.append(f"<section><h2>{escape(question.text)}</h2><p>{escape(candidate.text)}</p></section>")
    return """<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><title>联合问答实测示例</title>
<style>body{margin:40px auto;padding:0 24px;max-width:860px;background:#f2f7f6;color:#123544;font:17px/1.75 "PingFang SC",sans-serif}
section{background:white;border:1px solid #d4e3e1;border-radius:14px;padding:22px 30px;margin:22px 0}
h2{font-size:20px;color:#116854;margin:0 0 12px}p{white-space:pre-wrap;margin:0}</style>
<h1>学业与就业联合问答实测</h1>以下为第八批开发集的节选，已替换模拟学生姓名。引用序号保留，单独的资料卡未展示。""" + "".join(cards) + "</html>"


def calibration_review(directory):
    source, = directory.glob("裁判校准-*.json")
    report = read_calibration(source)
    labels = {"left": "回答一", "right": "回答二", "tie": "持平", "unresolved": "未判定",
              "pass": "通过", "fail": "未通过"}
    blocks = []
    for spec, row in zip(bank(), report["results"], strict=True):
        target = spec["预期"]
        comparison = row["comparison"]
        correct = {side: "pass" if target in (side, "tie") else "fail" for side in ("left", "right")}
        if (comparison["winner"] == target and len(set(comparison["votes"])) == 1
                and all(row[side]["verdict"] == correct[side] for side in correct)):
            continue
        def result(expected, actual):
            css = "ok" if expected == actual else "err"
            return f'<td>{labels[expected]}</td><td class="{css}">{labels[actual]}</td>'
        lines = "".join(
            f'<tr><td>{key}</td><td>{escape(spec[key])}</td>{result(correct[side], row[side]["verdict"])}</tr>'
            for key, side in (("回答一", "left"), ("回答二", "right")))
        votes = "、".join(labels[v] for v in comparison["votes"]) or "本组没有有效比较票"
        blocks.append(f"""<section><h2>第 {row['index']} 组　{escape(spec['问题'])}</h2>
        <p>依据　{escape(spec['核验依据'])}</p><table><tr><th>检验项</th><th>内容</th><th>预期</th><th>裁判</th></tr>
        {lines}<tr><td>比较</td><td>{votes}</td>{result(target, comparison['winner'])}</tr></table></section>""")
    return f"""<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><title>评分校准差异</title>
<style>body{{margin:38px auto;padding:0 24px;max-width:960px;background:#f2f7f6;color:#123544;font:16px/1.7 "PingFang SC",sans-serif}}
section{{background:white;border:1px solid #d4e3e1;border-radius:14px;padding:20px 28px;margin:20px 0}}
h2{{font-size:20px;margin:0}}p{{color:#536672}}table{{width:100%;border-collapse:collapse;text-align:left}}
td,th{{padding:7px 10px;border-top:1px solid #e2eae9}}td:not(:nth-child(2)){{width:90px}}th{{color:#687c7d}}
.err{{color:#ab451c;background:#fff0e3;font-weight:650}}.ok{{color:#096651}}</style>
<h1>评分模型校准　{len(blocks)} 组差异</h1>共 50 组合成题，以下列出与预期有差异或交换顺序后判断不一致的组。此处检验的是评分模型，题目独立于业务复测。
{''.join(blocks)}</html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    data = evaluate(args.directory)
    report = read_calibration(next(args.directory.glob("裁判校准-*.json")))
    for spec, record in zip(bank(), report["results"], strict=True):
        if record["comparison"]["winner"] == "unresolved":
            data["calibration_example"] = "未判定的校准题　" + spec["问题"]
            break
    save(args.directory / f"{TITLE}.html", render(data))
    save(args.directory / "联合问答实测示例.html", examples(args.directory))
    save(args.directory / "评分校准差异.html", calibration_review(args.directory))
