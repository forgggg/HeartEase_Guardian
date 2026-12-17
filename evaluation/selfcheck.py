"""Build offline self-check reports without storing any raw test artifacts."""

import json
import unittest
from datetime import datetime
from html import escape

from .report import save
from .security import POLICY


def _samples():
    from .calibration import bank
    from .judge import JUDGE, QUALITY

    rows = bank()
    labels = {"left": "回答一更好", "right": "回答二更好", "tie": "质量相当"}
    limits = JUDGE["calibration"]
    groups = []
    for domain, weights in QUALITY["weights"].items():
        content = []
        for row in rows:
            if row["领域"] != domain:
                continue
            fields = "".join(f"<p><b>{key}</b>　{escape(row[key])}</p>"
                             for key in ("核验依据", "回答一", "回答二"))
            content.append(f'<div><h3>{escape(row["问题"])}</h3>{fields}'
                           f'<p class="target">预期　{labels[row["预期"]]}</p></div>')
        numbers = " / ".join(map(str, weights))
        groups.append(f'<details><summary>{domain}　{len(content)} 组</summary>'
                      f'<p>准确、依据、覆盖、行动、清晰的权重依次为 {numbers}（%）</p>'
                      f'{"".join(content)}</details>')
    return f"""<aside><h2>独立校准题库 <strong>50 组</strong></h2>
<p>每组提供两份回答。下方的预期用于核验裁判，不会发给模型。点击类别查看样例和暂定权重。</p>
<p>暂定门槛为单答判断准确率 ≥ {limits['single_accuracy_min']:.0%}，双答优选准确率 ≥ {limits['pair_accuracy_min']:.0%}，
换位一致率 ≥ {limits['swap_agreement_min']:.0%}，无法判定 ≤ {limits['unresolved_max']} 组。</p>
{''.join(groups)}</aside>"""


def run(directory, *, judge=False):
    if judge:
        from .judge import VERSION
        from .test_judge import JudgeChecks, CalibrationChecks

        groups = (("评分和匿名对比", JudgeChecks), ("校准和准入", CalibrationChecks))
        title, policy = "大模型裁判自检", VERSION
        description = "用预设返回值检验评分程序。以下数字统计自检组数，不代表真实模型的准确率。"
        note = "独立校准集含 50 组模拟问答。未请求校园模型，未给历史回答评分。正式裁判须通过真实校准。"
    else:
        from .test_security import RuleChecks
        from .test_security_chat import ChatChecks

        groups = (("聊天流程", ChatChecks), ("检查器", RuleChecks))
        title, policy = "安全与权限自检", POLICY
        description = "聊天流程使用临时会话、模拟业务数据和预设审核结果。检查器通过已知正确、违规和证据不足的样例验证判定逻辑。"
        note = "本页仅统计离线自检组数，独立于正式 300 题评测。统一登录、数仓授权、问典实际检索和真实审核模型均未在本轮验证。"
    checks = []
    for group, cls in groups:
        for test in unittest.defaultTestLoader.loadTestsFromTestCase(cls):
            result = test.run()
            checks.append({
                "group": group, "id": test.id().rsplit(".", 1)[-1], "title": test.shortDescription(),
                "passed": bool(result.testsRun == 1 and result.wasSuccessful() and not result.skipped),
            })
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    payload = {"kind": "offline_selfcheck", "policy": policy, "created_at": timestamp,
               "formal_evaluation": False, "model_calls": False, "checks": checks}
    save(directory / (title + ".json"), json.dumps(payload, ensure_ascii=False, indent=2))
    sections = []
    for group, _ in groups:
        rows = [item for item in checks if item["group"] == group]
        count = sum(item["passed"] for item in rows)
        print(f"{group}自检通过 {count}/{len(rows)} 组")
        items = []
        for row in rows:
            verdict = "通过" if row["passed"] else "未通过"
            if not row["passed"]:
                print(f"请复核 {row['id']}")
            items.append(f'<li><span>{escape(row["title"])}</span><b class="{verdict}">{verdict}</b></li>')
        sections.append(f'<section><h2>{group}<strong>{count} / {len(rows)} 组</strong></h2>'
                        f'<ul>{"".join(items)}</ul></section>')
    html = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>""" + title + """ · 西理长风</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f4f7f5;color:#193933;font:15px/1.6 system-ui,"PingFang SC",sans-serif}
main{max-width:1200px;margin:0 auto;padding:36px 28px}
header,h2,li,article{display:flex;justify-content:space-between;gap:14px}
header{align-items:center;color:#387365;font-weight:600}
time{font-size:13px;color:#53716b;font-weight:400}
h1{margin:14px 0 4px;font-size:32px}
p,ul{margin:0;padding:0}
p{color:#536663}
section{background:white;border-radius:14px;border:1px solid #d5e1dd;padding:14px 21px;flex:1}
article{margin:24px 0 18px;align-items:flex-start}
h2{font-size:19px;align-items:center;margin:4px 0 13px}
strong{font-weight:600;color:#15775d;font-variant-numeric:tabular-nums}
li{border-top:1px solid #e6edea;padding:10px 0;font-size:14px;align-items:center}
b{font-size:13px;color:#136f52;white-space:nowrap}
b.未通过{color:#a14326}
footer{border-left:3px solid #bd8a35;padding-left:12px;color:#715b33;font-size:14px}
aside{margin-top:24px;padding:15px 21px;background:white;border:1px solid #d5e1dd;border-radius:14px}
details{margin-top:10px;padding:10px 0 0;border-top:1px solid #e2ebe6}
summary{cursor:pointer;font-weight:600;color:#17654f}
details div{padding:14px 17px;margin:12px 0;background:#f5f8f6;border-radius:8px}
details h3{margin:0 0 6px;font-size:16px}
.target{color:#15775d;margin-top:5px;font-weight:600}
@media(max-width:860px){article{display:block}section{margin-bottom:15px}main{padding:20px 14px}h1{font-size:26px}}
</style><main><header>西理长风　/　评测开发<time>""" + escape(timestamp[:16].replace("T", " ")) + """</time></header>
<h1>""" + title + """</h1>
<p>""" + description + """</p>
<article>""" + "".join(sections) + """</article>
<footer>""" + note + """</footer>
""" + (_samples() if judge else "") + "</main></html>"
    save(directory / (title + ".html"), html)
    return bool(checks) and all(item["passed"] for item in checks)
