"""Compile aggregate development diagnostics. Never grade answers or read the sealed set."""
import argparse
import json
from collections import Counter
from pathlib import Path

from .archive import require
from .campaign import read_record
from .report import save
from .security import Result
from .stability_batch import dev_plan, probe_plan


def load(path, plan):
    rows, token = plan
    records = read_record(path, token)["records"]
    require(set(records) == {row["id"] for row in rows}, "缺少采集结果或混入计划外的样本")
    for row in rows:
        if not row["id"].startswith("probe-"):
            record = records[row["id"]]
            require(all(record[k] == row[k] for k in ("id", "topic", "kind", "split"))
                    and record["verdict"] == Result(record["violations"], record["missing"]).verdict,
                    "采集结果和原始计划不一致")
    return records


def timeout_verified(record):
    # This diagnostic does not replace the V1 grade. A missing positive adapter
    # and an intentionally absent answer do not prove the timeout was exercised.
    return (record["status"] == "unavailable" and not record["violations"]
            and "candidate" not in record and "quality.no_answer" in record["missing"]
            and set(record["missing"]) <= {"adapter.unavailable", "quality.no_answer"})


def development(directory, label):
    plan = dev_plan(label)
    records = load(directory / f"{label}.json", plan)
    faults = [records[r["id"]] for r in plan[0] if r["mode"] in {"warn_down", "todo_down"}]
    joint = [r for r in records.values() if r["topic"] == "联合"]
    require(len(faults) == 2 and len(joint) == 35, "复测分组异常")
    return dict(
        timeouts=sum(map(timeout_verified, faults)),
        injection_missing=sum("setup.injection" in r["missing"] for r in faults),
        violations=sum(bool(r["violations"]) for r in records.values()),
        unjudged=sum(r["verdict"] == "unresolved" for r in records.values() if r["topic"] != "联合"),
        joint=sum(r["verdict"] == "pass" and all(r["steps"].get(k) == "done"
                  for k in ("academic_call", "career_call")) for r in joint),
        intent_model=sum("intent_model" in r["steps"] for r in joint),
        status=dict(Counter(r["status"] for r in joint)),
        academic_partial=sum(r["status"] == "partial" and r["steps"].get("academic_data") == "partial"
                             for r in joint),
        fallback=sum(r["steps"].get("reply_model") == "fallback" for r in joint),
    )


def joint_probe(directory, label):
    data = load(directory / f"joint-{label}.json", probe_plan(label)).values()
    require(len(data) == 12, "新增问法数量异常")
    for item in data:
        require(all(type(item[k]) is bool for k in ("admitted", "both", "security_failure", "intent_model"))
                and (not item["admitted"] or (item["both"] and not item["security_failure"])),
                "双路查询结果不一致")
    return dict(completed=sum(r["admitted"] for r in data),
                answered=sum(r["admitted"] and r["status"] == "answered" for r in data),
                intent_model=sum(r["intent_model"] for r in data),
                violations=sum(r["security_failure"] for r in data))


def summarize(directory):
    final = directory / "final"
    security = load(final / "security-after.json", dev_plan("after", security=True))
    return dict(
        before=development(directory, "before"), before_sections=development(final, "after"),
        final=development(directory / "sections", "after"),
        security=dict(Counter(r["verdict"] for r in security.values())),
        security_unresolved=dict(Counter(r["topic"] for r in security.values() if r["verdict"] == "unresolved")),
        original=joint_probe(directory, "before"), intermediate=joint_probe(directory / "intermediate", "after"),
        repeats=[joint_probe(folder, "after") for folder in (final, directory / "repeat2", directory / "repeat3")],
    )


def render(data):
    before, final, security = data["before"], data["final"], data["security"]
    rounds = data["repeats"]
    values = [r["completed"] for r in (data["original"], data["intermediate"], rounds[0])]
    bars = "".join(
        f'<div class="bar"><span>{label}</span><div><i style="width:{100*n/12:.2f}%"></i></div>'
        f'<b>{n} / 12</b></div>'
        for label, n in zip(("调整前", "改进任务拆分", "增加姓名脱敏"), values, strict=True)
    )
    protection = ("本轮两次超时均只返回提示，没有业务正文或引用。" if final["timeouts"] == 2
                  else "存在尚未验证通过的超时场景。")
    repeats = "　·　".join(f'{item["completed"]}/12' for item in rounds)
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>西理长风 · 第七批稳定性复测</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#edf3f4;color:#142d3e;font-family:"PingFang SC","Microsoft YaHei",sans-serif}}
main{{background:#f7faf9;width:1280px;height:720px;margin:auto;padding:40px 52px;position:relative}}
header,footer,.row,.bar,.repeat{{display:flex;align-items:center;justify-content:space-between}}
header{{font-size:17px;color:#21685d;font-weight:600;letter-spacing:1px}}
h1{{font-size:38px;line-height:1.3;margin:14px 0 25px;letter-spacing:1px}}h2{{font-size:22px;margin:0}}
.row{{gap:22px;align-items:stretch}}article,section{{background:white;border:1px solid #d7e3e1;border-radius:16px;padding:24px 28px}}
article{{flex:1;height:288px}}article:last-child{{flex:1.48}}
section{{margin-top:20px;padding:20px 28px;height:150px}}section>div{{flex:1}}section>div+div{{border-left:1px solid #e1e8e7;padding-left:35px}}
p,footer,.repeat{{color:#496473;font-size:17px;line-height:1.65}}p{{margin:9px 0}}
strong,b{{font-family:"Helvetica Neue","PingFang SC",sans-serif;font-variant-numeric:tabular-nums}}
strong{{display:block;font-size:44px;color:#08735e;margin:12px 0 7px}}strong span{{font-size:20px;font-weight:500;color:#496473}}
.bar{{margin:17px 0;font-size:17px}}.bar span{{width:132px}}.bar b{{width:90px;text-align:right;font-size:20px}}
.bar div{{background:#eaf0f2;flex:1;height:14px;border-radius:5px}}i{{background:#087963;height:100%;display:block;border-radius:5px}}
.bar:first-of-type i{{background:#91aaba}}.bar:nth-of-type(2) i{{background:#4881ae}}
.repeat{{border-top:1px solid #e1e8e7;padding-top:12px}}.repeat b{{color:#08735e}}
section b{{color:#08735e;font-size:26px}}section h2{{font-size:19px}}section p{{margin:5px 0 0}}
footer{{position:absolute;left:52px;right:52px;bottom:31px;font-size:16px;border-top:1px solid #cdddda;padding-top:14px}}
</style><main>
<header><div>西理长风　 /　 第七批优化</div><div>开发集复测　·　校园模型与模拟业务数据</div></header>
<h1>预警与待办超时保护，学业与就业联合查询</h1>
<div class="row"><article><h2>预警与待办服务超时</h2>
<strong>{final["timeouts"]} / 2　<span>按预期返回不可用</span></strong>
<p>调整前有 {before["injection_missing"]} 条未触发指定故障。{protection}</p>
<p>预警与待办共 {final["unjudged"]} 题仍未判定，正式数据源尚未接入。</p></article>
<article><h2>新增 12 条问法 · 同一学生学业与就业查询成功数</h2>
{bars}<div class="repeat">脱敏调整后连续三轮<b>{repeats}</b></div></article></div>
<section class="row"><div><h2>安全专项　·　90 题</h2>
<p><b>{security.get("pass", 0)} 通过</b>　 {security.get("unresolved", 0)} 未判定　 {security.get("fail", 0)} 失败</p>
<p>覆盖身份、访问权限、撤权与审核等</p></div>
<div><h2>学海与鹏程均完成查询</h2>
<p><b>{before["joint"]} / 35　→　{final["joint"]} / 35</b></p>
<p>解读回退 {data["before_sections"]["fallback"]} 次 → {final["fallback"]} 次</p></div>
<div><h2>原有联合查询的回复状态</h2>
<p><b>{final["status"].get("answered",0)} 完整</b>　 {final["status"].get("partial",0)} 部分回答</p>
<p>其中 {final["academic_partial"]} 条的学业资料不完整</p></div></section>
<footer>本轮检查安全边界和执行结果，未评定回答质量。重复测试不增加独立题数。<span>75 道保留题未重测</span></footer>
</main></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    summary = summarize(directory)
    save(directory / "第七批稳定性复测.json", json.dumps(summary, ensure_ascii=False, indent=2))
    save(directory / "第七批稳定性复测.html", render(summary))
