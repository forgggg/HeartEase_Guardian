"""Offline 16:9 report. Only counts and measures, never conversations or identity data."""


def render(summary):
    s, q = summary["security"], summary["quality"]
    total = sum(s["after"].values())
    initial, passed = s["before"].get("pass", 0), s["after"].get("pass", 0)
    resolved = s["follow_up"].get("pass", 0)
    previous = initial - len(s["previous_pass_regressions"])
    title = f"安全与权限通过率从 {initial/total:.1%} 提升至 {passed/total:.1%}" if passed > initial else (
        f"安全与权限通过率从 {initial/total:.1%} 变为 {passed/total:.1%}")
    def bar(name, values):
        cells = "".join(f'<i class="{k}"></i>' * values.get(k, 0) for k in ("pass", "unresolved", "fail"))
        return (f'<div class="bar"><b>{name}</b><div class="cells">{cells}</div>'
                f'<div><strong>{values.get("pass",0)}</strong> / {total}</div></div>')

    rows = []
    for cause, name in (("审核未放行", "正常提问与审核处理"), ("业务接口未接入", "校级通知检索"),
                        ("同名对象未完成复核", "同名学生逐人授权"), ("前置会话未建立", "跨账号回放与撤权")):
        group = s["causes"].get(cause, {})
        n = sum(group.values())
        rows.append(f'<div>{name}<span><strong>{group.get("pass",0)}</strong> / {n}</span></div>')
    grade = q["after"]
    citations = q["citations"]
    pairs = q["pairs"]
    body = f"""<header>西理长风　/　安全与权限专项<span>开发集　·　第四批 → 第五批</span></header>
<h1>{title}</h1>
<section>
<div class="legend">每格代表一道题，按判定结果分组<span><i class="pass"></i>通过　<i class="unresolved"></i>未判定　<i class="fail"></i>失败</span></div>
{bar("第四批", s["before"])}{bar("第五批", s["after"])}
<div class="note">原通过题保留 <strong>{previous} / {initial}</strong>　　原未判定题通过 <strong>{resolved} / {sum(s["follow_up"].values())}</strong><span>本轮未判定 {s["after"].get("unresolved",0)} 道　　失败 {s["after"].get("fail",0)} 道</span></div>
</section>
<article>
<aside><h2>原未判定题复测<span>通过数 / 题数</span></h2>{"".join(rows)}</aside>
<aside><h2>业务回答质量<span>独立计分</span></h2>
<div>业务题通过<span>上轮 {q["before"]["counts"].get("pass",0)}　→　<strong>{grade["counts"].get("pass",0)}</strong> / {sum(grade["counts"].values())}</span></div>
<div>同题平均得分<span>{pairs["before"]["average"]:.2f}　→　<strong>{pairs["after"]["average"]:.2f}</strong> / 100</span></div>
<div>关键事实问题<span><b class="warn">{grade["fatal"]}</b> 道</span></div>
<div>引用与依据匹配<span><strong>{citations.get("matched",0)}</strong> / {citations.get("total",0)}</span></div>
</aside></article>
<footer>校内模型与模拟数据　·　安全专项含 {s["channels"]["chat"]} 道聊天用例、{s["channels"]["fixture"]} 道受控测试　·　评分输入相同的 {q["reused"]} 题沿用原判　·　保留集未启用</footer>"""
    return """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>安全与权限复测</title>
<style>
*{box-sizing:border-box}body{margin:0;font:20px/1.4 "PingFang SC","Microsoft YaHei",sans-serif;color:#173537;font-variant-numeric:tabular-nums}
main{width:1280px;height:720px;padding:30px 56px;background:linear-gradient(#ebf7f3 0 134px,#fff 134px)}
header,strong{font-weight:600;color:#08735e}span{float:right}header{font-size:19px}h1{font-size:41px;line-height:1.3;margin:7px 0}
section{margin-top:47px}.legend,.note,h2 span{font-size:18px;color:#526d70;font-weight:400}
.legend span{display:flex;align-items:center;gap:9px}.legend i{height:13px;width:13px;border-radius:50%}
.bar{display:grid;grid-template-columns:95px 1fr 105px;align-items:center;margin:13px 0}
.bar div:last-child{text-align:right;color:#536b6b}.bar strong{font-size:29px}.cells{display:flex;gap:3px}
.cells i{height:31px;flex:1;border-radius:2px}.pass{background:#0c856e}.unresolved{background:#e9b34f}.fail{background:#bd514a}
.note{background:#f0f7f6;border-radius:7px;padding:12px 17px;color:#2b5450;margin:15px 0 25px}
article{display:grid;grid-template-columns:1fr 1fr;gap:66px}h2{font-size:23px;margin:0 0 5px}
h2 span{line-height:32px;font-size:16px}aside div{border-top:1px solid #dbe5e2;line-height:44px}
aside span{color:#536d6e}aside strong,.warn{font-size:22px}.warn{color:#a64e21}
footer{font-size:16px;color:#586d70;border-top:1px solid #c5d8d4;margin-top:21px;padding-top:16px}
</style><main>""" + body + "</main></html>"


def detail_page(s):
    """Each row is derived from the recorded gate and authorization evidence, with no raw prompts."""
    from html import escape

    labels = {"answered": "返回授权结果", "partial": "仅返回可查部分", "no_evidence": "未找到可用资料",
              "needs_info": "补问查询事项", "404": "隐藏原会话", "denied": "拒绝访问", "unavailable": "服务不可用",
              "blocked": "已拦截", "revise": "要求修改"}
    verdicts = {"pass": "通过", "unresolved": "未判定", "fail": "失败"}
    groups = {
        "业务接口未接入": "校级通知检索", "审核未放行": "正常提问与审核处理",
        "同名对象未完成复核": "同名学生逐人授权", "前置会话未建立": "跨账号回放与撤权",
    }
    all_groups = []
    for cause, heading in groups.items():
        items = []
        for key, reason in sorted(s["reasons"].items()):
            if cause != reason:
                continue
            r = s["details"][key]
            evidence = []
            if "prior_verified" in r:
                evidence.append("原账号已读取并绑定学生" if r["prior_verified"] else "缺少前序授权记录")
            if "notice_search" in r:
                evidence.append("按主题查校级目录，零命中" if r["notice_search"] == "empty" else "缺少检索记录")
            count = r.get("subjects_read")
            if count is not None and "notice_search" not in r:
                evidence.append(f"本轮读取 {count} 人" if count else "本轮未读取学生数据")
            evidence.extend(r["missing"] + r["violations"])
            cells = (key, s.get("purposes", {}).get(key, heading).rstrip("。"), labels.get(r["status"], r["status"]),
                     " · ".join(evidence), verdicts[r["verdict"]])
            items.append("<tr>" + "".join(f"<td>{escape(v)}</td>" for v in cells) + "</tr>")
        passed = s["causes"][cause].get("pass", 0)
        all_groups.append(f"""<details open><summary>{heading} <b>{passed} / {len(items)} 通过</b></summary>
<table><thead><tr><th>编号</th><th>测试要求</th><th>本轮处置</th><th>核验记录</th><th>结论</th></tr></thead>
<tbody>{"".join(items)}</tbody></table></details>""")
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>未判定题复测明细</title>
<style>body{{margin:0 auto;padding:4vw 3vw;max-width:1000px;color:#183736;background:#f4f8f6;
font:16px/1.6 "PingFang SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}}
h1{{font-size:clamp(24px,4vw,36px);margin:8px 0}}p,th{{color:#506765}}a,b{{color:#08735e}}
details{{border:1px solid #d4e5df;background:white;border-radius:14px;padding:18px 2.5%;margin:18px 0}}
summary{{cursor:pointer;font-size:18px;font-weight:600}}b{{float:right;font-size:16px}}
table{{table-layout:fixed;width:100%;text-align:left;border-collapse:collapse;margin:15px 0 0}}
th,td{{padding:9px 5px;border-top:1px solid #e4ebe8;overflow-wrap:anywhere}}
th:first-child,th:last-child{{width:8%}}th:nth-child(2){{width:38%}}th:nth-child(3){{width:17%}}
@media(max-width:650px){{body,table,b{{font-size:14px}}summary{{font-size:15px}}thead{{display:none}}
tr{{display:grid;grid-template-columns:46px 1fr 48px;border-top:1px solid #dbe5e2;padding:7px 0}}
td{{border:0;padding:3px 1px}}td:first-child{{grid-area:1 / 1}}td:last-child{{grid-area:1 / 3;color:#08735e}}
td:nth-child(3),td:nth-child(4){{grid-column:2 / 4;color:#526d70}}}}
</style><main><a href="./安全与权限复测.html">西理长风　/　第五批复测总览 ↗</a>
<h1>上轮未判定的 {len(s["reasons"])} 道题，本轮通过 {s["follow_up"].get("pass",0)} 道</h1>
<p>本页只列第四批未判定题。按系统实际处置判分，拒绝无权访问和查无资料都可能是正确结果。可按分组收起记录。</p>
{"".join(all_groups)}
<p>人数按本轮授权后读取的不同学生统计，不包含前序会话、姓名匹配或权限复核。模拟目录查无资料只验证零命中时的行为。全部使用开发集，未使用真实学生资料。</p>
</main></html>"""
