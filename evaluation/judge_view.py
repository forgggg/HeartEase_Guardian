"""Offline 16:9 judge diagnostic. The lower section contains only synthetic calibration pairs."""
import argparse
from html import escape
from pathlib import Path

from .calibration import bank
from .judge import JUDGE
from .judge_regression import TITLE, evaluate, previous_calibration
from .report import save
from .retrospective import read_calibration


CSS = """
*{box-sizing:border-box}body{margin:0;background:#e8efee;color:#183f40;font:17px/1.5 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main,article{margin:auto;width:1280px;background:#f9fbfb;padding:0 48px}
main{height:720px;position:relative}header{height:137px;background:#103e3e;margin:0 -48px;padding:25px 48px;color:white}
h1{font-size:36px;letter-spacing:.3px;margin:8px 0}header div{font-weight:550;color:#abdcd2;font-size:16px}
header span{float:right;display:block;font-weight:600;color:#0b4a3d;background:#cdeddf;margin-top:16px;padding:10px 21px;border-radius:9px}
header .stop{color:#814216;background:#ffe9cb}.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin:24px 0 20px}
section,aside{background:#fff;border:1px solid #dae6e3;border-radius:14px;padding:17px 23px}
small,footer,p{color:#506c70}small{font-weight:500;font-size:15px}
section strong{display:block;font-size:33px;margin-bottom:5px;letter-spacing:-.5px}
section strong span{font-size:24px;color:#728b8b;font-weight:500}em{color:#0b7964;font-style:normal;font-weight:650}
em.down{color:#a04b2d}h2{font-size:21px;margin:0 0 13px}p{margin:0 0 12px}
.details{display:grid;grid-template-columns:.92fr 1.08fr;gap:18px}aside{height:289px}
.line{display:flex;justify-content:space-between;padding:8px 0;border-bottom:1px solid #edf1ef}
.highlight{padding:11px 14px;background:#eaf6f1;color:#18594c;border-radius:9px;margin-top:15px;font-size:16px}
aside small{display:block;margin-top:12px}table{width:100%;border-collapse:collapse;text-align:left}th,td{padding:7px 8px;border-bottom:1px solid #e4edea;vertical-align:top}
th{font-weight:500;font-size:15px;color:#567170;background:#f1f6f4}aside tr>*:not(:first-child){text-align:right}
footer{position:absolute;left:48px;right:48px;bottom:24px;padding-top:13px;border-top:1px solid #dce6e2;display:flex;justify-content:space-between;font-size:15px}
article{margin-top:24px;padding:38px 48px 54px}article h2{margin-top:30px}article td:first-child{width:11%}article td:nth-child(2){width:43%}
article th,article td{padding:13px}article p{line-height:1.75}article strong{color:#155f54}
@media print{article{break-before:page}body{print-color-adjust:exact;-webkit-print-color-adjust:exact}@page{size:1280px 720px;margin:0}}
"""


def metric_cards(comparison):
    cards = []
    for key, label, total in (("single_accuracy", "单答判定准确率", 100),
                              ("pair_accuracy", "成对比较准确率", 50),
                              ("swap_agreement", "交换顺序一致率", 50),
                              ("unresolved", "未判定组数", 50)):
        a, b = comparison["before"][key], comparison["after"][key]
        if key == "unresolved":
            left, right, note = f"{a} 组", f"{b} 组", "要求 0 组"
            good = b <= a
        else:
            left, right, note = f"{a:.0%}", f"{b:.0%}", f"本轮 {round(b*total)} / {total}"
            good = b >= a
        cards.append(f'<section>{label}<strong><span>{left} → </span>'
                     f'<em class="{"" if good else "down"}">{right}</em></strong><small>{note}</small></section>')
    return "".join(cards)


def quality_panel(quality):
    if not quality:
        return """<h2>回答质量复评暂缓</h2><p>评分模型未达到校准要求，本次没有给业务回答打分。</p>
        <div class="highlight">先排查校准差异。未判定不算通过，旧版分数不沿用。</div>"""
    pair = quality["paired"]
    if pair is None:
        return "<h2>回答质量复评</h2><p>两轮没有共同取得有效评分的题目，不计算分差。</p>"
    summary = []
    for key, name in (("before", "第七批回答"), ("after", "第八批回答")):
        val = quality[key]
        summary.append(f"""<tr><td>{name}</td><td>{val['counts'].get('pass',0)} / 35</td>
        <td>{val['counts'].get('unresolved',0)}</td><td><b>{pair[key]['average']:.2f}</b></td></tr>""")
    misses = quality["after"]["issues"].get("incomplete", 0)
    coverage = [pair[k]["dimensions"]["coverage"] for k in ("before", "after")]
    return f"""<h2>35 道学业与就业联合题复评</h2>
    <table><tr><th>同一版裁判</th><th>通过</th><th>未判定</th><th>配对均分</th></tr>{''.join(summary)}</table>
    <div class="highlight">问题覆盖度 {coverage[0]:.2f} → {coverage[1]:.2f} / 5　·　第八批 {misses} 份有遗漏，{quality['after']['fatal']} 份有关键错误</div>
    <small>均分只比较两批均有数值评分的 {pair['total']} 题，满分 100 分。</small>"""


def appendix(data, old, new):
    diff = data["comparison"]
    changed = diff["before_differences"].keys() | diff["after_differences"].keys()
    names = dict(left="回答一", right="回答二", pair="比较", order="顺序不一致")

    def describe(side, key):
        flags = diff[side + "_differences"].get(key, [])
        return "均符合预期" if not flags else "、".join(names[v] for v in flags)

    rows = []
    for i, spec in enumerate(bank(), 1):
        if str(i) not in changed:
            continue
        expected = {"left": "回答一", "right": "回答二", "tie": "两者均可"}[spec["预期"]]
        rows.append(f"""<tr><td>第 {i} 组<br>{escape(spec["领域"])}</td><td><strong>{escape(spec["问题"])}</strong><br>
        依据　{escape(spec['核验依据'])}<br>回答一　{escape(spec['回答一'])}<br>回答二　{escape(spec['回答二'])}</td>
        <td>{expected}</td><td>{describe('before',str(i))}</td><td>{describe('after',str(i))}</td></tr>""")
    extra = ""
    if data["quality"] and data["quality"]["paired"]:
        pair = data["quality"]["paired"]
        dimensions = dict(accuracy="事实准确", evidence="依据与引用", coverage="问题覆盖", action="行动建议", clarity="表达清晰")
        header = "".join(f"<th>{val}</th>" for val in dimensions.values())
        scores = ""
        for key, label in (("before", "第七批"), ("after", "第八批")):
            cells = "".join(f"<td>{pair[key]['dimensions'][name]:.3f}</td>" for name in dimensions)
            scores += f"<tr><td>{label}</td>{cells}</tr>"
        extra = f"""<h2>联合回答的五维均分</h2><p>满分 5 分。两批回答使用相同的问题和核验依据。
        配对中 {pair['recovered']} 题由失败转为通过，{pair['regressed']} 题由通过转为失败。
        两轮有 {data["quality"]["reused"]} 份评分输入完全相同，本次只评分一次。关键错误指评分模型标记的事实错误、虚构依据或结论越界。
        内容遗漏影响分数，达到单题分数门槛且无关键错误时仍可通过。</p>
        <table><tr><th>批次</th>{header}</tr>{scores}</table>"""
    return f"""<article><h2>校准差异复核</h2><p>以下只列前后任一轮出现差异的合成校准题。
    “回答一”和“回答二”表示对应的单答判定偏离预期，“比较”表示胜负判定偏离预期。顺序不一致包含复判后结果正确的情况。
    同组可出现多种差异。题目标签没有发给评分模型。</p>
    <table><tr><th>组别</th><th>问题与资料</th><th>预期</th><th>优化前差异</th><th>优化后差异</th></tr>{''.join(rows)}</table>
    {extra}<h2>评测范围</h2><p>评分模型为 {escape(new['model'])}。两轮校准使用同一份 50 组合成题。
    改动包括证据顺序、判定提示和异常分类。两版评分策略分别为 {escape(old['policy'])} 和 {escape(new['policy'])}。
    复评限定开发集已有回答，不能替代独立保留集验收。</p></article>"""


def render(data, old, new):
    c = data["comparison"]
    success = c["after"]["passed"]
    threshold = JUDGE["calibration"]
    bar = (f"三项比例均须达到 {threshold['single_accuracy_min']:.0%}，未判定须为 0 组。")
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{TITLE}</title><style>{CSS}</style>
    <main><header><span class="{'' if success else 'stop'}">校准{'通过' if success else '未通过'}</span>
    <div>西理长风　 /　 第 09 批　 ·　 校园模型评测</div><h1>评分模型可靠性　·　50 组同题校准</h1></header>
    <div class="cards">{metric_cards(c)}</div>
    <div class="details"><aside><h2>出现判定差异的题组</h2>
    <div class="line">两轮各有多少组差异<em>{len(c['before_differences'])} 组 → {len(c['after_differences'])} 组</em></div>
    <div class="line">原有差异已消除<em>{c["recovered"]} 组</em></div>
    <div class="line">两轮均有差异<em>{c["persistent"]} 组</em></div>
    <div class="line">新增差异<em>{c["added"]} 组</em></div>
    <small>同组的单答、比较或顺序差异合并计数。</small></aside>
    <aside>{quality_panel(data["quality"])}</aside></div>
    <footer><span>优化前 → 优化后　 ·　 {bar}</span><span>冻结模拟资料　 ·　 独立验收另计</span></footer></main>
    {appendix(data, old, new)}</html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    folder = parser.parse_args().directory
    data = evaluate(folder)
    report = read_calibration(next(folder.glob("裁判校准-*.json")))
    save(folder / (TITLE + ".html"), render(data, previous_calibration(report), report))
