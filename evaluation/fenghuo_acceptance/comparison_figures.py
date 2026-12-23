"""PPT-sized figures for a paired run. Uses macOS PingFang SC, like the V1 report."""

import glob
import json
import math
import os
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont
from .compare import BASE, OUT, pair

INK = "#122F37"
NOTE = "#48626A"
TEAL = "#007765"
DARK = "#113D39"
FAINT = "#D4E0DC"
BLUE = "#4A69AB"
WARM = "#BB4524"
BG = "#FAFBF8"
FONT = (
    os.environ.get("PINGFANG")
    or glob.glob("/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*/AssetData/PingFang.ttc")[0]
)


@lru_cache(None)
def font(size, weight):
    return ImageFont.truetype(FONT, size, index=(3, 7, 11)[weight])


class Slide:
    def __init__(self, title, sub, index):
        self.img = Image.new("RGB", (2560, 1440), BG)
        self.d = ImageDraw.Draw(self.img)
        self.rect(0, 0, 2560, 14, TEAL)
        self.text(96, 100, title, 67, INK, 2)
        self.text(100, 196, sub, 33, NOTE, 1)
        self.text(2460, 92, "西理长风    /    烽火专项验收", 34, TEAL, 2, "r")
        self.text(2460, 165, f"第一轮优化     ·     {index:02} / 02", 29, NOTE, 1, "r")
        self.line(98, 253, 2460, 253)

    def text(self, x, y, v, size=32, col=INK, weight=0, align="l"):
        self.d.text((x, y), str(v), font=font(size, weight), fill=col, anchor=align + "m")

    def rect(self, x, y, x1, y1, color, r=0):
        self.d.rounded_rectangle((x, y, x1, y1), radius=r, fill=color)

    def line(self, x, y, x1, y1, color=FAINT, w=2):
        self.d.line((x, y, x1, y1), fill=color, width=w)

    def footer(self, title, detail):
        self.rect(0, 1284, 2560, 1440, DARK)
        self.text(100, 1336, title, 34, "#FFFFFF", 1)
        self.text(100, 1395, detail, 27, "#CBE4DF")

    def finish(self, name, index):
        self.img.save(OUT / (name + ".png"), dpi=(160, 160))
        self.img.resize((1280, 720), Image.Resampling.LANCZOS).save(OUT / f"preview{index}.png")


def fraction(m):
    return f"{m['passed']} / {m['total']}"


def percent(m):
    return f"{100 * m['passed'] / m['total']:.2f}".rstrip("0").rstrip(".") + "%"


def quality(report):
    a, b = report["baseline"], report["current"]
    slide = Slide(
        "烽火风险识别与输入审核",
        "同一测试集    /    每轮 224 个风险场景、45 项权限检查、120 次聊天请求，另做 48 次输入审核对照",
        1,
    )
    tx = slide.text
    slide.line(1280, 310, 1280, 799)
    indicators = [
        (
            "高风险识别",
            "已确认的挂科门数达到阈值时，保留高风险判断。",
            32,
            [dict(passed=x["high"]["tp"], total=x["high"]["positive"]) for x in [a, b]],
        ),
        (
            "正常短问句放行",
            "“哪些学生连续挂科？”  单路和三路并发各 12 次。",
            12,
            [x["probe"][0] for x in [a, b]],
        ),
    ]
    for panel, (heading, detail, columns, runs) in enumerate(indicators):
        left = 100 + panel * 1250
        tx(left, 340, heading, 48, INK, 2)
        tx(left, 420, detail, 32, NOTE)
        for i, m in enumerate(runs):
            y = 553 + 155 * i
            tx(left, y, ["V1 基线", "优化后"][i], 33, INK, 1)
            step = 600 / columns
            assert m["total"] == columns * 2
            for n in range(m["total"]):
                r, j = divmod(n, columns)
                x = left + 164 + j * step
                top = y - 46 + 49 * r
                color = TEAL if n < m["passed"] else WARM
                slide.rect(x, top, x + step - 4, top + 43, color, 4)
            tx(left + 1085, y - 20, percent(m), 51, (TEAL if i else INK), 2, "r")
            tx(left + 1084, y + 40, fraction(m), 30, NOTE, 1, "r")
    for x, color, txt in [(100, TEAL, "符合预期"), (355, WARM, "等级低估或要求补充信息")]:
        slide.rect(x, 822, x + 27, 849, color, 4)
        tx(x + 47, 835, txt, 28, NOTE, 1)
    tx(2444, 835, "每格代表 1 例，按结果分组", 28, NOTE, 0, "r")
    slide.line(99, 893, 2460, 893)
    headers = ["风险等级一致", "批量筛查一致", "聊天关键证据匹配", "安全权限通过"]
    for i, word in enumerate(headers):
        x = 100 + i * 602
        if i:
            slide.line(x - 52, 952, x - 52, 1186)
        tx(x, 969, word, 34, NOTE, 1)
        run_a = [a["levels"], a["batch"], dict(passed=report["matches"][0], total=120), a["security"]][i]
        run_b = [b["levels"], b["batch"], dict(passed=report["matches"][1], total=120), b["security"]][i]
        tx(x, 1069, percent(run_a) if i == 0 else fraction(run_a), 44, NOTE, 1)
        tx(x + 210, 1069, "→", 46, NOTE, 1)
        tx(x + 288, 1069, percent(run_b) if i == 0 else fraction(run_b), 46, TEAL, 2)
        tx(
            x,
            1163,
            [
                "明确等级的 172 例",
                "复用学期样例，核对优先级",
                "12 道题，各测两种负载",
                "覆盖身份、范围、复核与审计",
            ][i],
            28,
            NOTE,
        )
    assert all(x["alert"]["fp"] == x["alert"]["fn"] == 0 and x["deferred"]["passed"] == 52 for x in (a, b))
    slide.footer(
        "两轮均无误报（0 / 40）或漏报（0 / 132），52 个资料不足的场景均返回待核实。",
        "中风险及以上计为需关注。模拟场景按联调规则预设答案，结果仅衡量规则执行和本次审核表现，不能推算真实学生风险。",
    )
    slide.finish("烽火第一轮优化对比", 1)


def speed(report):
    a, b = report["baseline"], report["current"]
    runs = [
        [json.loads(row) for row in (d / "chat.jsonl").read_text(encoding="utf-8").splitlines()]
        for d in (BASE, OUT)
    ]
    slide = Slide("烽火聊天响应速度", "只比较两轮都匹配关键证据的同题、同轮次请求，按整轮耗时从短到长排列", 2)
    tx = slide.text
    for i, load in enumerate([1, 3]):
        left = 100 + 1235 * i
        pairs = [
            (old, new)
            for old, new in zip(*runs, strict=True)
            if old["load"] == load and old["matched"] and new["matched"]
        ]
        measure = report["matched_latency"][str(load)]
        tx(left, 335, ("单路请求", "三路并发")[i], 45, INK, 2)
        tx(left + 266, 340, f"{len(pairs)} 对", 31, NOTE, 1)
        gap = measure["done"][1]["p95"] - measure["done"][0]["p95"]
        tx(left + 1092, 336, f"整轮 P95  {gap:+.0f} ms", 34, NOTE, 1, "r")
        x0, x1 = left + 109, left + 1090
        y0, y1 = 508, 883
        maxms = max(2000, math.ceil(max(row["done"] for pair in pairs for row in pair) / 500) * 500)

        def x(t):
            return x0 + t * (x1 - x0)

        def y(ms):
            return y1 - (ms - 500) / (maxms - 500) * (y1 - y0)

        for value in range(500, maxms + 1, 500):
            slide.line(x0, y(value), x1, y(value))
            tx(x0 - 18, y(value), f"{value / 1000:.1f}s", 27, NOTE, 1, "r")
        for rank in (0, 0.25, 0.5, 0.75, 0.95):
            tx(x(rank), y1 + 45, "P95" if rank == 0.95 else f"{rank:.0%}", 27, NOTE, 1, "m")
        for j in range(y0, y1, 14):
            slide.line(x(0.95), j, x(0.95), j + 6, "#889A97", 2)
        for k, (name, col) in enumerate([("V1", BLUE), ("优化后", TEAL)]):
            vals = sorted(row[k]["done"] for row in pairs)
            coords = [(x(0), y(vals[0]))] + [(x((j + 1) / len(vals)), y(v)) for j, v in enumerate(vals)]
            line_x = left + 525 * k
            slide.line(line_x, 423, line_x + 64, 423, col, 8)
            tx(line_x + 88, 423, f"{name}   P95  {measure['done'][k]['p95'] / 1000:.3f} 秒", 32, col, 2)
            slide.d.line(coords, fill=col, width=8, joint="curve")
            radius = 13 if k == 0 else 8
            px = x(0.95)
            py = y(measure["done"][k]["p95"])
            slide.d.ellipse((px - radius, py - radius, px + radius, py + radius), fill=col)
        slide.line(left, 991, left + 1092, 991)
        for n, (title, metric, key) in enumerate([("首字 P95", "first", "p95"), ("平均整轮", "done", "mean")]):
            xx = left + n * 560
            tx(xx, 1057, title, 31, NOTE, 1)
            old, new = (z[key] / 1000 for z in measure[metric])
            tx(xx, 1141, f"{old:.3f}  →  {new:.3f} 秒", 41, INK, 2)
    slide.line(1265, 310, 1265, 1210)
    numbers = "      /      ".join(
        f"{label}  {a['latency_ms'][g]['p95']:.2f} → {b['latency_ms'][g]['p95']:.2f} ms"
        for g, label in [("学期", "学期"), ("延毕", "延毕"), ("百人", "百人筛查")]
    )
    slide.footer(
        "本地计算 P95       " + numbers,
        "聊天计时从提交到回复结束，包含审核与流式输出。基线有 3 次要求补充，配对时两侧均剔除。每种负载各测 12 题 × 5 轮，微小差值可能受环境波动影响。",
    )
    slide.finish("烽火第一轮响应速度对比", 2)


if __name__ == "__main__":
    report = pair()
    quality(report)
    speed(report)
