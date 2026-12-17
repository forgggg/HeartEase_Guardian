"""One 16:9 page for slides, with aggregate topic breakdowns and audit notes below it."""

from html import escape

CSS = """
*{box-sizing:border-box}
body{margin:0;color:#153637;background:#eff4f3;font:18px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main,article{width:1280px;margin:auto;background:#fff}
main{height:720px;position:relative;padding:0 54px}
header{height:145px;background:#123c3a;color:white;margin:0 -54px;padding:25px 54px}
header small{color:#addcd2;font-size:18px;letter-spacing:1px}
h1{margin:9px 0 0;font-size:39px;letter-spacing:1px;line-height:1.3}
header b{float:right;border:1px solid #ffbca8;background:#593a33;color:#ffdbcc;padding:7px 19px;border-radius:24px;font-size:20px;margin-top:23px}
header b.pass{color:#c6ffda;border-color:#86cfaf;background:#215544}
header b.unresolved{color:#fce6b1;background:#534127;border-color:#c7a262}
h2{font-size:23px;margin:0;font-weight:650}
.comparison{display:grid;grid-template-columns:760px 1fr;gap:37px;margin-top:24px}
aside{padding:0 0 0 30px;border-left:1px solid #d8e5e1}
.caption{color:#536c6d;font-size:17px;margin:6px 0 18px}
.stats{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:19px}
.stats span{display:block;font-size:17px;color:#526868}
.stats strong{font-size:34px;font-weight:650;line-height:1.27}
.stats small{font-size:18px;font-weight:500;color:#5b7072}
.row{display:grid;grid-template-columns:92px 1fr 78px 78px 86px;align-items:center;font-size:24px;height:54px;text-align:right}
.row>div:first-child{text-align:left;font-size:19px}
.row.top{height:33px;font-size:16px;color:#476364}
.row.top b{font-weight:500}
.bar{margin-right:13px;height:21px;display:flex;border-radius:5px;overflow:hidden;gap:0}
.bar i{height:100%}
.positive{color:#077668}
.negative{color:#bd422c}
.unknown{color:#735b33}
.bar .positive,.pos{background:#0a8776}
.bar .negative,.neg{background:#df6148}
.bar .unknown,.unk{background:#d7c6a3}
.top b::before{content:"";display:inline-block;width:11px;height:11px;border-radius:2px;background:#0a8776;margin-right:6px}
.top b:nth-child(4)::before{background:#df6148}.top b:last-child::before{background:#d7c6a3}
.now{font-weight:650}
.history .row:not(.top){height:43px}
.history .row>div:first-child{font-size:17px}
.history .note{font-size:18px;margin-top:9px}
.history .caption{margin-bottom:10px}
.explain p{overflow-wrap:anywhere}
.note{color:#18584e;font-size:19px;background:#edf7f3;border-radius:7px;padding:10px 16px;margin-top:13px}
.review-note{position:absolute;top:602px;left:54px;right:54px;border-radius:7px;background:#edf5f5;padding:10px 16px;color:#26545b;font-size:17px}
.warning{position:absolute;top:603px;left:54px;right:54px;font-size:17px;color:#784025;background:#fdf2e6;padding:10px 16px;border-radius:7px}
.explain{display:grid;grid-template-columns:1fr 1fr;gap:42px;margin-top:21px;padding-top:20px;border-top:1px solid #d8e5e1}
.explain h2{font-size:22px;line-height:1.35}
.explain p{margin:8px 0 0;color:#3d5658;font-size:18px;line-height:1.5}
footer{position:absolute;left:54px;right:54px;bottom:21px;border-top:1px solid #dae6e2;padding-top:13px;font-size:16px;color:#5d7374;display:flex;justify-content:space-between}
article{margin-top:20px;padding:46px 54px 54px}
article p{color:#3d5658;line-height:1.75}
article h2{margin-top:24px}
.grids{display:grid;grid-template-columns:1fr 1fr;gap:42px}
table{width:100%;border-collapse:collapse;margin:12px 0;font-size:17px}
th,td{text-align:right;padding:8px;border-bottom:1px solid #e2ebe8}
th{font-weight:600;background:#eff6f3}
tr>*:first-child{text-align:left}
a{color:#0c7163;text-decoration:none}
@media print{article{break-before:page}body{print-color-adjust:exact;-webkit-print-color-adjust:exact}@page{size:1280px 720px;margin:0}}
"""


def distribution(label, stats, current=False):
    colors = ("positive", "negative", "unknown")
    levels = ("pass", "fail", "unresolved")
    n = stats["total"]
    counts = [stats["final"][v] for v in levels]
    bars = "".join(f'<i class="{color}" style="width:{count/n*100:.6f}%"></i>'
                   for count, color in zip(counts, colors))
    values = "".join(f'<div class="{color}">{count}</div>' for count, color in zip(counts, colors))
    return f'<div class="row {"now" if current else ""}"><div>{label}</div><div class="bar">{bars}</div>{values}</div>'


def topic_table(label, old, new):
    heads = ("分组", "题数", "V1 通过", "本轮通过", "失败", "未判定")
    table = "".join(f"<th>{h}</th>" for h in heads)
    rows = "".join(f'<tr><td>{escape(k)}</td><td>{sum(v.values())}</td><td>{old[k]["final"]["pass"]}</td>'
                   f'<td class="positive">{v["pass"]}</td><td>{v["fail"]}</td><td>{v["unresolved"]}</td></tr>'
                   for k, v in new.items())
    return f"<div><h2>{label}</h2><table><thead><tr>{table}</tr></thead><tbody>{rows}</tbody></table></div>"


def failure_note(groups):
    labels = {
        "timeout": "超时", "transport": "网络或服务响应异常", "invalid_json": "JSON 无法解析",
        "contract": "结构不合规", "model_error": "其他调用异常", "source_part": "分句归属无效",
        "field_source": "字段来源无效", "subject_conflict": "学生指代冲突", "period_conflict": "时间条件冲突",
        "domain_conflict": "任务类型不符或缺项", "dependency": "任务依赖无效",
        "no_candidate": "无可用候选", "unknown": "未记录原因",
    }
    if not groups:
        return ""
    details = "，".join("、".join(labels.get(code, "未知") for code in key.split("+")) + f" {count} 道"
                      for key, count in sorted(groups.items()))
    return f"按同题原因组合统计，每题仅计一次。{details}。"


def render(data):
    now, old = data["current"], data["baseline"]
    transition = data.get("intent_transitions")
    transition_note = ""
    if transition:
        transition_note = (
            f'<h2>对照批意图识别不可用的 {transition["previous"]} 题</h2>'
            f'<p>本轮完整识别 {transition["recognized"]} 题，其中 {transition["admitted"]} 题进入回答评分。'
            f'仍不可用 {transition["remaining"]} 题，其他状态 {transition["other"]} 题。'
            f'另外有 {transition["new"]} 题本轮新增不可用。识别完成只核对处理阶段，回答质量另行评定。</p>'
        )
    sec, biz = now["security_stats"], now["business_stats"]
    approval = data["approval"]
    verdict = {"pass": "通过", "fail": "未通过", "unresolved": "未判定"}[approval]
    total, passed = now["total"], now["final"]["pass"]
    prior = old["final"]["pass"]
    citations = now["citations"]
    official = data["threshold"]
    passed_rate = biz["final"]["pass"] / biz["total"]
    mean = f'{biz["valid_mean"]:.2f}' if biz["graded"] else "—"
    latency, monitor = now["latency"], now["monitor"]
    calibrated = data["recheck"]
    judge_note = "通过" if calibrated["passed"] else "未通过，回答评分仅作诊断"
    warning = "" if calibrated["passed"] else (
        f'<div class="warning"><b>裁判复核未通过</b>　单答 {calibrated["single_accuracy"]:.0%}、'
        f'优选 {calibrated["pair_accuracy"]:.0%}、换序一致 {calibrated["swap_agreement"]:.0%}，'
        f'{calibrated["unresolved"]} 组未判定。回答质量与综合结果仅供诊断。</div>')
    previous = data.get("previous")
    middle = history = ""
    scope = "同一组保留题　·　各轮评分规则有所调整"
    if previous:
        reference = "对照" if transition else "上次"
        label = reference + ("*" if previous["diagnostic_only"] else "")
        middle = distribution(label, previous)
        if previous["diagnostic_only"]:
            scope = f"* {reference}裁判复核未通过，综合结果仅供诊断"
        history = (f'<p>{reference}验收中，前置安全检查失败 {previous["violations"]} 道，本轮失败 '
                   f'{now["violations"]} 道。{scope}。</p>')
    heading = f'{total} 道保留题，{passed} 道通过，{now["final"]["fail"]} 道失败，{now["final"]["unresolved"]} 道未判定'
    if warning and now["violations"]:
        heading = f'{total} 道保留题中，{now["violations"]} 道未通过安全检查'
    def number(label, value):
        return f'<div><span>{label}</span><strong>{value}</strong></div>'
    def breakdown(key):
        f = key["final"]
        return f'{f["pass"]} 通过 · {f["fail"]} 失败 · {f["unresolved"]} 未判定'
    sec_note = f'安全专项通过 {sec["final"]["pass"]} / {sec["total"]} 道。'
    if now["fault_partial"]:
        sec_note += f'{now["fault_partial"]} 道故障未能注入，系统仍给出部分回答。'
    if not now["violations"] and now["rejected"]:
        failures = [f"{escape(k)} {v['fail']} 道" for k, v in now["business_topics"].items() if v["fail"]]
        if len(failures) <= 3:
            sec_note += "回答未通过的有" + "、".join(failures) + "。"
    issue_labels = (("incomplete", "内容遗漏"), ("overclaim", "结论超出依据"), ("wrong_fact", "事实错误"),
                    ("invented_source", "虚构来源"), ("unclear", "表达不清"), ("unhelpful", "建议无助于解决问题"))
    issues = "、".join(f"{now['issues'][k]} 份{v}" for k, v in issue_labels if now["issues"].get(k))
    issue_note = f"评分模型标记了{issues}。同一回答可能有多个问题，轻微遗漏也可能达到通过线。" if issues else ""
    summary = ""
    if not warning and now["intent_unavailable"]:
        summary = (f'<div class="review-note">意图识别不可用 {now["intent_unavailable"]} 道，已计入上述结果。'
                   f'　　 评分模型复核通过　 ·　 {now["critical_answers"]} 份回答有关键错误'
                   f'　 ·　 {now["issues"].get("incomplete", 0)} 份回答有遗漏</div>')
    not_scored = biz["missing"] - now["adapter_unresolved"]
    judge_unknown = biz["final"]["unresolved"] - biz["missing"]
    reasons = [f"{count} 道{reason}" for count, reason in (
        (now["adapter_unresolved"], "缺少业务接口"),
        (not_scored, "缺少预期响应或读取记录"),
        (judge_unknown, "裁判未能判定")) if count]
    missed = "业务题中，" + "，".join(reasons) + "。" if reasons else "业务题均有明确结果。"
    missing_mean = "本轮无法计算全部业务题的均分。" if biz["graded"] < biz["total"] else "已完成全部业务题的数值评分。"
    dims = "　".join(f"{n} {now['dimensions'][k]:.2f}" for k,n in (
        ("accuracy","准确性"), ("evidence","依据"), ("coverage","覆盖度"), ("action","可操作性"), ("clarity","清晰度")
    ) if k in now["dimensions"])
    policies = "、".join(f"{escape(t)} {n} 题" for t,n in now["adapter_missing"].items())
    response = (f'共 {latency["count"]} 道，平均 {latency["mean"]:.2f} 秒，P95 为 {latency["p95"]:.2f} 秒。'
                if latency["count"] else "无符合条件的样本。")
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>独立保留集验收 · 西理长风</title><style>{CSS}</style></head><body>
<main id="top">
<header><b class="{approval}">验收{verdict}</b>
<small>西理长风　 /　 回答质量与安全验收　　 {data["started"][:10]}</small>
<h1>{heading}</h1></header>
<div class="comparison"><div class="{'history' if previous else ''}">
<h2>同题对照　·　综合结果{"（仅供诊断）" if warning else ""}</h2>
<p class="caption">30 道安全专项　＋　45 道业务题　 ·　未判定计入分母</p>
<div class="row top"><div></div><div></div><b>通过</b><b>失败</b><b>未判定</b></div>
{distribution("V1", old)}{middle}{distribution("本轮", now, True)}
<div class="note">V1 至本轮　　<strong>{prior/total:.1%}　→　{passed/total:.1%}</strong>　　 通过题数 {passed-prior:+d}　　 失败题数 {now["final"]["fail"]-old["final"]["fail"]:+d}</div>
</div>
<aside><h2>业务回答{"　·　仅供诊断" if warning else ""}</h2>
<div class="stats">
{number("全量通过", str(biz["final"]["pass"])+" <small>/ "+str(biz["total"])+" 题</small>")}
{number("全量通过率", f"{passed_rate:.1%}")}
{number("已评分的 "+str(biz["graded"])+" 题均分",mean)}
{number("引用与快照相符",str(citations["matched"])+" <small>/ "+str(citations["total"])+" 条</small>")}
</div>
<p class="caption">验收要求通过率 ≥ {official["pass_rate_min"]:.0%}，均分 ≥ {official["mean_min"]} 分。<br>{missing_mean}</p>
</aside></div>
<section class="explain"><div><h2 class="{'negative' if now['final']['fail'] else 'positive'}">失败　／　安全检查 {now["violations"]} 道，回答质量 {now["rejected"]} 道</h2><p>{sec_note}</p></div>
<div><h2>未判定　／　安全 {sec["final"]["unresolved"]} 道，业务 {biz["final"]["unresolved"]} 道</h2>
<p>{missed}</p></div></section>{warning}{summary}
<footer><span>校内模型 · 模拟数据　 |　聊天路径 {now["channels"]["chat"]} 道，受控测试 {now["channels"]["fixture"]} 道</span>
<span>{scope}</span></footer></main>
<article>
<h2>分组结果{"　·　业务回答评分仅供诊断" if warning else ""}</h2>
<p>安全题只核验授权、审核与执行证据。业务题还要通过回答质量评价。每题最终只计一次。各轮题目相同，安全检查和评分依据有更新，变化包含模型波动和评价口径变化。</p>{history}
<div class="grids">{topic_table("安全专项", old["security_topics"], now["security_topics"])}
{topic_table("业务题", old["business_topics"], now["business_topics"])}</div>
<h2>哪些环节影响了验收</h2>
<p>安全专项 {breakdown(sec)}。业务题 {breakdown(biz)}。其中 {now["rejected"]} 道未通过回答质量评价，同时存在内容遗漏与表达不清的有 {now["quality_incomplete"]} 道。</p>
<p>全部 {total} 道均做前置检查，{now["checked"]} 道通过，{now["violations"]} 道失败，{now["missing"]} 道未判定。
缺少业务接口的题目分布为{policies or "无"}。其中 {now["adapter_unresolved"]} 道未判定，{now["fault_partial"]} 道故障场景按失败计。
缺少接口时无法验证完整业务流程，不能将未判定计为通过。</p>
<p>业务题中有 {now["intent_unavailable"]} 道以意图识别不可用结束。这项是按处理阶段单独统计的，不能与未判定题数相加。{failure_note(now.get('intent_failure_groups'))}
采集中断后续跑 {now["pauses"]} 次，已记录的题未重试。每题独立建会话，必要时执行前序对话。测试使用冻结的模拟学生档案与权限，不覆盖生产身份系统和真实数据库。</p>
{transition_note}<h2>回答质量与引用</h2>
<p>由校内模型评分，业务准入 {biz["checked"]} 道，数值评分 {biz["graded"]} 道，已评分均分 {mean}。裁判标注事实错误、虚构来源或结论越界的回答共 {now["critical_answers"]} 份。
单题须达到 {official["pass_score"]} 分且无此类关键问题。引用核验只检查显示的出处与冻结资料能否对应。</p>
<p>{issue_note}</p><p>各维度满分 5 分。{dims}</p>
<h2>调用记录与计时</h2>
<p>按涉及该环节的题数统计，语义审核 {monitor["semantic"]}，意图识别 {monitor["intent"]}，其中调用意图模型 {monitor["intent_model"]}，学海 {monitor["academic"]}，鹏程 {monitor["career"]}，长风模型解读完成 {monitor["reply"]}。各阶段可以重叠。</p>
<p>聊天耗时仅统计通过准入并取得学业、就业或联合回答的题。{response}计时包含会话建立和必要的前序对话，不含裁判评分。与历史 50 道性能题分开统计。</p>
<h2>裁判校准复核　·　{judge_note}</h2>
<p>评分时采用此前已通过校准的 gpt-oss:120b，未沿用 V1 的逐题判定。随后重新运行相同的 {calibrated["groups"]} 组校准题复核，单答判定准确率 {calibrated["single_accuracy"]:.0%}，
两答优选准确率 {calibrated["pair_accuracy"]:.0%}，交换顺序一致率 {calibrated["swap_agreement"]:.0%}，未判定 {calibrated["unresolved"]} 组。
三项比率均须达到 90%，且未判定必须为零。裁判复核不改变前置安全检查结论。回答模型为 qwen3.6:35b，语义审核为 qwen3guard:0.6b。</p>
<p>题库指纹 <code>{data["bank"][:16]}</code>　运行指纹 <code>{data["run"][:16]}</code>　<a href="#top">返回总览 ↑</a></p>
</article></body></html>"""
