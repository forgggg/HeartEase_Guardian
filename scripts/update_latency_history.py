"""Append a 50-question benchmark and refresh the ranked latency chart."""

import argparse
import csv
import io
import json
import math
import re
from pathlib import Path
from statistics import mean

HISTORY = Path(__file__).resolve().parents[1] / "docs/assets/西理长风V1-50题整轮耗时历史.csv"
KEYS = ["顺序", "题号", "场景", "模拟问句"]


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        rows = list(reader)
        fields = reader.fieldnames or []
    if len(fields) != len(set(fields)) or not set(KEYS).issubset(fields):
        raise ValueError("列名重复或缺少题号、场景、顺序、模拟问句")
    if len(rows) != 50 or any(None in row or None in row.values() for row in rows):
        raise ValueError("须提供 50 条列数一致的记录")
    if any(len({row[k] for row in rows if row[k].strip()}) != 50 for k in ("题号", "模拟问句")):
        raise ValueError("题号和问句必须唯一且非空")
    if any(row["顺序"] != str(i) for i, row in enumerate(rows, 1)):
        raise ValueError("须按原测试顺序排列")
    return fields, rows


def build_samples(fields, rows):
    batches = [col.removesuffix("整轮秒") for col in fields if col.endswith("整轮秒")]
    if not batches or fields != KEYS + [b + s for b in batches for s in ("整轮秒", "核验")]:
        raise ValueError("历史列须按每批整轮秒、核验成对排列")
    samples = []
    for batch in batches:
        times = sorted(float(row[batch + "整轮秒"]) for row in rows)
        checks = [row[batch + "核验"] for row in rows]
        if any(t <= 0 or not math.isfinite(t) for t in times):
            raise ValueError(f"{batch} 耗时必须为正的有限秒数")
        if set(checks) - {"通过", "未通过"}:
            raise ValueError(f"{batch} 缺少明确核验结果")
        samples.append(dict(label=batch, times=times, verified=checks.count("通过")))
    return samples


def update(history, add=None, chart=None):
    fields, rows = read_rows(history)
    if add:
        batch, path = add
        if not re.fullmatch(r"[\w-]{1,24}", batch) or batch + "整轮秒" in fields:
            raise ValueError("批次名无效或已经存在，禁止覆盖原始记录")
        columns, extra = read_rows(Path(path))
        new_fields = [batch + s for s in ("整轮秒", "核验")]
        if not set(new_fields).issubset(columns):
            raise ValueError(f"对照表须含 {new_fields}")
        for old, new in zip(rows, extra):
            if any(old[k] != new[k] for k in KEYS):
                raise ValueError(f"原第 {old['顺序']} 题与新记录不一致")
            old.update({key: new[key] for key in new_fields})
        fields.extend(new_fields)
    samples = build_samples(fields, rows)
    if chart:
        source = chart.read_text(encoding="utf-8")
        data = json.dumps(samples, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
        revised, n = re.subn(r"^const samples = \[.*\]$", lambda _: "const samples = " + data, source, flags=re.M)
        if n != 1 or 'id="cf-latency-percentiles"' not in source:
            raise ValueError("未找到唯一的整轮耗时图数据位置")
    if add:
        content = io.StringIO()
        writer = csv.DictWriter(content, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        temp = history.with_suffix(".csv.tmp")
        temp.write_text(content.getvalue(), encoding="utf-8-sig")
        temp.replace(history)
    if chart and revised != source:
        chart.write_text(revised, encoding="utf-8")
    return samples


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--add", nargs=2, metavar=("批次", "对照表.csv"))
    parser.add_argument("--chart", type=Path, help="要刷新的整轮耗时图路径")
    args = parser.parse_args()
    for sample in update(HISTORY, args.add, args.chart):
        t = sample["times"]
        print(f"{sample['label']}  平均 {mean(t):.3f} 秒  P95 {t[47]:.3f} 秒  核验 {sample['verified']}/50")
