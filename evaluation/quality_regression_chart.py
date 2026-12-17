"""Self-contained development report and side-by-side examples, using only gated exports."""
from html import escape

FOCUS = {
    "H-I09": ("学业", "上学期成绩评价", "先核对学期，缺少对应记录时说明依据和下一步。"),
    "C14": ("就业", "与往届同学的相似之处", "比较可核实的工作内容，保留求职意向未知的说明。"),
}
DIMENSIONS = ("事实准确", "证据支持", "问题覆盖", "后续行动", "表述清晰")
VERDICTS = {"pass": "通过", "fail": "未通过", "unresolved": "未判定"}


def score(grade):
    return f'{grade["score"]:g}' if grade.get("score") is not None else "—"


def dimension(grade, i):
    values = grade.get("dimensions") or []
    return values[i] if len(values) > i else "—"


def render(summary):
    q, security = summary["quality"], summary["security"]
    a, b = q["before"], q["after"]
    total = sum(q["totals"].values())
    safety = security["after"]
    citations = q["citations"]
    rechecks = "　".join(f"{escape(key)} 单独补测　{score(row.get('before',{}))} → {score(row.get('after',{}))} 分"
                         for key, row in summary.get("recheck", {}).items())
    note = f"<div class='extra'>{rechecks}　·　补测结果未计入整轮均分</div>" if rechecks else ""
    cards = []
    for uid, (domain, name, adjustment) in FOCUS.items():
        item = summary["details"][uid]
        old, new = item["before"], item["after"]
        rows = []
        for index, label in enumerate(DIMENSIONS):
            first, last = dimension(old, index), dimension(new, index)
            strips = "".join('<i class="on"></i>' if last != "—" and j < last else "<i></i>" for j in range(5))
            rows.append(f'<div class="row">{label}<div class="strip">{strips}</div>'
                        f'<div class="pair">{first}<span>→</span><b>{last}</b></div></div>')
        cards.append(f"""<article><div class="case">{domain}　{uid}<span>{VERDICTS[new["verdict"]]}</span></div>
<h2>{name}</h2><div class="score">{score(old)}<span>→</span><b>{score(new)}</b><small> / 100</small></div>
<p>{adjustment}</p>{"".join(rows)}</article>""")
    return """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>第六批回答质量复测</title>
<style>
*{box-sizing:border-box}body{margin:0;font:20px/1.45 "PingFang SC","Microsoft YaHei",sans-serif;color:#18393b;
font-variant-numeric:tabular-nums}main{width:1280px;height:720px;padding:28px 54px;background:linear-gradient(#e8f7f2 0 133px,#fff 133px)}
header,b,.case,a{color:#08705b;font-weight:600}header{font-size:19px}header a,.case span{float:right}
h1{font-size:40px;margin:6px 0 40px;line-height:1.35}section{display:grid;grid-template-columns:1fr 1fr;gap:74px}
article{position:relative}.case{font-size:18px}.case span{font-size:16px;padding:2px 12px;border:1px solid #b9dcd1;border-radius:20px}
h2{margin:11px 0 4px;font-size:26px}.score{position:absolute;right:0;top:30px;font-size:29px;color:#677f80}
.score b{font-size:36px}small{font-size:17px}.score span,.pair span{font-size:19px;margin:0 11px;color:#92a7a7}
p{margin:5px 0 15px;color:#526b6d;font-size:18px}
.row{display:grid;grid-template-columns:114px 1fr 86px;align-items:center;border-top:1px solid #dfebe8;height:43px;font-size:19px}
.strip{display:flex;gap:6px}.strip i{flex:1;height:10px;background:#e6efed;border-radius:2px}.strip i.on{background:#16816b}
.pair{text-align:right;color:#657f7d}.pair b{font-size:22px}
aside{margin-top:25px;padding:16px 25px;background:#edf7f4;display:flex;justify-content:space-between;border-radius:9px;
font-size:18px;color:#456361}aside b{display:block;font-size:26px;line-height:1.5}
footer{color:#526c6c;font-size:16px;margin-top:15px}a{text-decoration:none}.extra{font-size:17px;color:#345f56;margin-top:8px}
</style>""" + f"""<main>
<header>西理长风　/　回答质量复测　·　第五批 → 第六批<a href="重点问答对照.html">开发集　·　校内模型与模拟数据</a></header>
<h1>业务题通过 {b["counts"].get("pass",0)} / {total}，关键事实问题从 {a["fatal"]} 道变为 {b["fatal"]} 道</h1>
<section>{"".join(cards)}</section>
<aside>
<div>业务题通过数<b>{a["counts"].get("pass",0)} → {b["counts"].get("pass",0)}</b></div>
<div>同题平均分<b>{q["pairs"]["before"]["average"]:.2f} → {q["pairs"]["after"]["average"]:.2f}</b></div>
<div>安全与权限通过<b>{safety.get("pass",0)} / {sum(safety.values())}</b></div>
<div>引用与依据匹配<b>{citations.get("matched",0)} / {citations.get("total",0)}</b></div>
<div>业务题未判定<b>{b["counts"].get("unresolved",0)} 道</b></div>
</aside>
<footer>各维度满分 5 分，色条表示第六批得分。{total} 道业务题重新运行，{len(q["newly_scored"])} 道由校内裁判重新评分，{q["reused"]} 道评分输入完全相同，沿用原判。保留集未启用。</footer>{note}</main></html>"""


def detail_page(summary):
    sections = []
    for uid, (domain, _, _) in FOCUS.items():
        item = summary["details"][uid]
        def block(which, label, key):
            grade = item[which]
            answer = escape(item[key] or "该题未通过准入，未展示回答。")
            return (f'<article><h3>{label}　{score(grade)} 分　·　{VERDICTS[grade["verdict"]]}</h3>'
                    f'<div>{answer}</div></article>')
        evidence = "".join(f"<li>{escape(c)}</li>" for c in item["citations"])
        if evidence:
            evidence = f"<h3>第六批引用</h3><ul>{evidence}</ul>"
        dimensions = "".join(f'<li>{label}　{dimension(item["before"], i)} → {dimension(item["after"], i)}</li>'
                             for i, label in enumerate(DIMENSIONS))
        sections.append(f"""<section><small>{domain}　/　{uid}</small><h2>{escape(item["question"])}</h2>
<ul class="dims">{dimensions}</ul><div class="columns">{block("before","第五批","old_answer")}
{block("after","第六批","answer")}</div>{evidence}</section>""")
    for uid, item in summary.get("other_changes", {}).items():
        sections.append(f"""<section><small>其他变动　/　{escape(uid)}</small>
<h2>{escape(item['question'])}</h2><div class="columns">
<article><h3>第五批　{score(item['before'])} 分</h3><div>{escape(item['old_answer'])}</div></article>
<article><h3>第六批　{score(item['after'])} 分</h3><div>{escape(item['answer'])}</div></article>
</div></section>""")
    for uid, record in summary.get("recheck", {}).items():
        sections.append(f"""<section><small>单独补测　/　{escape(uid)}　·　未计入整轮均分</small>
<h2>{escape(record.get('question',''))}</h2><article>
<h3>补测　{score(record.get('after',{}))} 分　·　{VERDICTS[record['verdict']]}</h3>
<div>{escape(record.get('answer','未通过准入，本题不展示回答。'))}</div></article></section>""")
    return """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>重点问答对照</title>
<style>
body{background:#f2f7f5;color:#18383b;margin:0 auto;max-width:1160px;padding:32px 3%;font:17px/1.65 "PingFang SC",sans-serif}
a,small{color:#06705e;font-weight:600}section{margin:24px 0;padding:26px;border-radius:16px;background:white;border:1px solid #d8e7e1}
h1,h2,h3{line-height:1.4;margin:8px 0 14px}h2{font-size:24px}h3{font-size:18px}
.columns{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin:18px 0}
article{padding:20px;border-radius:8px;background:#f6f8f9}article:last-child{background:#edf8f3}
article div{white-space:pre-wrap;overflow-wrap:anywhere}ul{list-style:none;padding:0;margin:0;color:#455e5b;font-size:15px}
.dims{display:flex;flex-wrap:wrap;gap:5px 26px}p{color:#476460}
@media(max-width:780px){.columns{grid-template-columns:1fr}section{padding:16px}}
</style><a href="第六批回答质量复测.html">西理长风　/　复测总览 ↗</a><h1>重点问答的前后对照</h1>
<p>展示送给独立裁判的去标识问答。各维度满分 5 分，综合分按题目类别加权。下方引用仅用于核对模拟记录。</p>
""" + "".join(sections) + "</html>"
