"""Append verified module measurements and refresh the module latency comparison.

Run from the project root with python -m scripts.update_module_latency.
"""
import argparse
import csv
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from statistics import mean

from scripts.update_latency_history import HISTORY, read_rows

MODULES = HISTORY.with_name("西理长风V1-模块与并发耗时历史.csv")
SERIAL, INTENT, PARALLEL = "单人50题", "复杂意图20题", "三人并发60次"
SIZES = {SERIAL: 50, INTENT: 20, PARALLEL: 60}
STAGES = {
    "input_review": "输入审核", "intent": "意图识别", "xuehai": "学海",
    "pengcheng": "鹏程", "reply_model": "长风解读", "output_review": "输出审核",
}
METRICS = ["整轮", "首段", *STAGES.values(), "首段至结束"]
FIELDS = ["批次", "场景", "序号", "题号", "核验", *(name + "毫秒" for name in METRICS)]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_lines(path):
    with path.open(encoding="utf-8") as file:
        for line in file:
            yield json.loads(line)


def record(batch, scene, index, row):
    if not isinstance(row["ok"], bool):
        raise ValueError("缺少核验结果")
    result = dict(批次=batch, 场景=scene, 序号=str(index), 题号=row["case"],
                  核验="通过" if row["ok"] else "未通过")
    times = [row.get("done"), row.get("first"), *(row["trace"].get(k) for k in STAGES), row.get("stream")]
    for name, value in zip(METRICS, times):
        result[name + "毫秒"] = "" if value is None else str(round(value, 6))
    return result


def serial_records(batch, path):
    _, reference = read_rows(HISTORY)
    rows = [r for r in read_json(path)["rows"] if r["trial"] == 1]
    if len(rows) != len(reference):
        raise ValueError("串行测试须包含同一组 50 题")
    for i, (r, ref) in enumerate(zip(rows, reference), 1):
        item = record(batch, SERIAL, i, r)
        if (r["case"] != ref["题号"] or r["message"] != ref["模拟问句"]
                or item["核验"] != ref.get(batch + "核验")
                or not math.isclose(r["done"], float(ref[batch + "整轮秒"]) * 1000, abs_tol=0.051)):
            raise ValueError(f"第 {i} 题与整轮历史不一致")
        yield item


def complex_records(batch, path):
    from scripts.benchmark_intent import CASES

    with path.open(encoding="utf-8-sig", newline="") as file:
        data = list(csv.DictReader(file))
    if len(data) != len(CASES):
        raise ValueError("复杂意图题数不一致")
    for i, (r, case) in enumerate(zip(data, CASES), 1):
        model_time = float(r["模型毫秒"])
        if (r["题号"] != f"I{i:02d}" or (r["模拟问句"], r["期望任务"]) != case
                or r["核验"] not in {"通过", "未通过"} or not 0 < model_time < math.inf
                or (r["核验"] == "通过" and (r["实测任务"] != case[1] or r["请求状态"] != "ok"))):
            raise ValueError(f"第 {i} 题与复杂意图基准不一致")
        yield record(batch, INTENT, i, {
            "case": r["题号"], "ok": r["核验"] == "通过", "trace": {"intent": float(r["意图毫秒"])},
        })


def parallel_records(batch, directories):
    from scripts.benchmark_parallel import WAVES

    seen = set()
    for run, directory in enumerate(directories):
        for i, r in enumerate(parallel_run(directory)):
            if r["id"] in seen or r["case"] != WAVES[i // 3][i % 3]:
                raise ValueError("并发测试重复或问句顺序有误")
            seen.add(r["id"])
            yield record(batch, PARALLEL, run * 30 + i + 1, r)


def parallel_run(directory):
    _, reference = read_rows(HISTORY)
    plan = {r["caseId"]: r["message"] for r in read_json(directory / "plan.json")}
    if plan != {r["题号"]: r["模拟问句"] for r in reference}:
        raise ValueError("并发问题与原题库不一致")
    traces = defaultdict(lambda: defaultdict(float))
    for span in read_lines(directory / "timing-live.jsonl"):
        if span["module"] in STAGES:
            duration = span["end_ns"] - span["start_ns"]
            if duration < 0:
                raise ValueError("计时错误")
            traces[span["request_id"]][span["module"]] += duration / 1e6
    rows = list(read_lines(directory / "parallel.jsonl"))
    if len(rows) != 30 or {r["id"] for r in rows} != set(traces):
        raise ValueError("请求与计时记录不匹配")
    for i, r in enumerate(rows):
        if (r["wave"], r["account"]) != (i // 3 + 1, i % 3) or r["case"] not in plan:
            raise ValueError("并发轮次、账号顺序或题号不一致")
        if i % 3 == 2:
            wave = rows[i-2:i+1]
            if max(t["start"] for t in wave) >= min(t["start"] + t["done"]/1000 for t in wave):
                raise ValueError("同轮三次请求未同时在途")
        stream = r["done"] - r["first"] if r["first"] is not None else None
        yield dict(r, trace=traces[r["id"]], stream=stream)


def samples(rows):
    groups = defaultdict(list)
    for r in rows:
        if (set(r) != set(FIELDS) or r["场景"] not in SIZES or r["核验"] not in {"通过", "未通过"}
                or not re.fullmatch(r"[\w-]{1,24}", r["批次"])):
            raise ValueError("批次或记录无效")
        groups[r["场景"], r["批次"]].append(r)
    keys = {}
    result = []
    for (scene, batch), group in groups.items():
        cases = [(r["序号"], r["题号"]) for r in group]
        if (len(group) != SIZES[scene] or keys.setdefault(scene, cases) != cases
                or any(n != str(i) for i, (n, _) in enumerate(cases, 1))):
            raise ValueError(f"{batch} {scene} 题号、顺序或条数不一致")
        metrics = {}
        for metric in METRICS:
            k = metric + "毫秒"
            values = sorted(float(r[k]) for r in group if r[k] != "")
            if any(t < 0 or not math.isfinite(t) for t in values):
                raise ValueError("耗时须为有限非负数")
            if metric == ("意图识别" if scene == INTENT else "整轮") and (len(values) != len(group) or values[0] <= 0):
                raise ValueError(f"{scene} 缺少耗时")
            if values:
                metrics[metric] = values
        result.append(dict(scene=scene, batch=batch, metrics=metrics))
    return result


def update(history, additions, chart=None):
    rows = []
    if history.exists():
        with history.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
    results = samples(rows + additions)
    if chart:
        data = json.dumps(results, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
        source = chart.read_text(encoding="utf-8")
        revised, n = re.subn(r"^const cohorts = \[.*\]$", lambda _: "const cohorts = " + data, source, flags=re.M)
        if n != 1 or 'id="cf-module-latency"' not in source:
            raise ValueError("找不到模块耗时图数据位置")
    if additions:
        temp = history.with_suffix(".csv.tmp")
        with temp.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=FIELDS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows + additions)
        temp.replace(history)
    if chart and revised != source:
        chart.write_text(revised, encoding="utf-8")
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch")
    parser.add_argument("--serial", type=Path, help="50 题 results.json")
    parser.add_argument("--complex", type=Path, help="意图专项测试 CSV")
    parser.add_argument("--parallel", type=Path, nargs=2, help="两轮并发测试目录，每轮 30 次请求")
    parser.add_argument("--chart", type=Path)
    args = parser.parse_args()
    if bool(args.batch) != bool(args.serial or args.complex or args.parallel):
        parser.error("新增测试记录须同时指定批次和测试数据")
    additions = []
    for path, reader in ((args.serial, serial_records), (args.complex, complex_records), (args.parallel, parallel_records)):
        if path:
            additions.extend(reader(args.batch, path))
    for item in update(MODULES, additions, args.chart):
        for name, times in item["metrics"].items():
            print(item["scene"], item["batch"], name, len(times), f"平均 {mean(times):.3f} ms",
                  f"P95 {times[math.ceil(.95 * len(times))-1]:.3f} ms")
