"""Draw the 16:9 slide from scored observations. PingFang SC on macOS."""

import glob
import math
import os
from functools import lru_cache
from PIL import Image, ImageDraw, ImageFont
from .results import CHAT, OUT, read

data = read("summary.json")
canvas = Image.new("RGB", (2560, 1440), "#FAFBF8")
draw = ImageDraw.Draw(canvas)
ink, muted, rule = "#102D34", "#486067", "#CFDAD7"
green, teal, blue, warm = "#006955", "#158277", "#3564AE", "#B34422"
fontpath = (
    os.environ.get("PINGFANG")
    or glob.glob("/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*/AssetData/PingFang.ttc")[0]
)


@lru_cache(None)
def font(size, weight):
    return ImageFont.truetype(fontpath, size, index=(3, 7, 11)[weight])


def text(x, y, value, size=32, color=ink, weight=0, align="l"):
    draw.text((x, y), str(value), font=font(size, weight), anchor=align + "m", fill=color)


def line(x1, y1, x2, y2, color=rule, w=2):
    draw.line((x1, y1, x2, y2), color, width=w)


def rect(x1, y1, x2, y2, color, r=0):
    draw.rounded_rectangle((x1, y1, x2, y2), radius=r, fill=color)


def pct(n, d):
    return f"{100 * n / d:.2f}".rstrip("0").rstrip(".") + "%"


def ratio(group):
    return f"{group['passed']} / {group['total']}"


a, h = data["alert"], data["high"]
c1, c3 = data["chat"]["1"], data["chat"]["3"]
levels, security = data["levels"], data["security"]
matrix = data["matrix"]
assert sum(r["total"] - r["passed"] for r in (c1, c3)) == 3
assert matrix["high"]["medium"] == 4 and len(data["errors"]) == 4
assert all(x["question"] == 12 and x["status"] == "revise" for x in CHAT if not x["matched"])
rect(0, 0, 2560, 14, green)
text(98, 100, "烽火学业风险预警", 66, ink, 2)
line(680, 68, 680, 129, "#ABC3BE", 3)
text(718, 104, "独立专项验收", 49, green, 1)
text(2458, 82, "西理长风   /   联调基线 01", 32, green, 2, "r")
text(2458, 136, read("chat-design.json")["start"][:10].replace("-", "."), 27, muted, 1, "r")
text(
    100,
    193,
    f"{data['grades']['total']} 个模拟场景     ·     {security['total']} 项权限检查     ·     {len(CHAT)} 次聊天请求",
    34,
    muted,
)
line(100, 244, 2460, 244)
items = [
    ("风险识别准确率", pct(a["tp"] + a["tn"], a["n"]), f"{a['tp'] + a['tn']} / {a['n']}   有无风险", green),
    ("误报率", pct(a["fp"], a["negative"]), f"{a['fp']} / {a['negative']}   低风险", green),
    ("漏报率", pct(a["fn"], a["positive"]), f"{a['fn']} / {a['positive']}   中高风险", green),
    ("等级准确率", pct(levels["passed"], levels["total"]), ratio(levels) + "   等级一致", ink),
    ("高风险低估率", pct(h["fn"], h["positive"]), f"{h['fn']} / {h['positive']}   降为中风险", warm),
    ("安全权限", ratio(security), "六类检查通过", green),
]
for j, (k, v, n, color) in enumerate(items):
    x = [100, 535, 898, 1265, 1680, 2105][j]
    if j:
        line(x - 46, 299, x - 46, 473)
    text(x, 309, k, 35, ink, 1)
    text(x, 391, v, 75, color, 2)
    text(x, 471, n, 28, muted, 1)
line(100, 531, 2460, 531)
text(100, 602, "风险等级对照", 44, ink, 2)
text(100, 669, "行是预期结果，列是烽火实际返回的结果", 30, muted)
labels = ["低风险", "中风险", "高风险", "待核实"]
keys = ["low", "medium", "high", "unknown"]
for j, k in enumerate(labels):
    text(448 + 197 * j, 754, k, 32, muted, 1, "m")
    y = 844 + 90 * j
    text(106, y, k, 34, ink, 1)
    for i, v in enumerate(keys):
        x = 448 + 197 * i
        n = matrix[keys[j]].get(v, 0)
        bg = "#D4EBE3" if i == j else "#FFE1D1" if n else "#EDF2F0"
        fg = green if i == j else warm if n else "#80918E"
        rect(x - 94, y - 41, x + 94, y + 41, bg, 9)
        text(x, y, n if n else "–", 41, fg, 2 if n else 0, "m")
text(101, 1217, "2 门挂科、另 1 门待录入，4 例均从高风险降为中风险。", 33, warm, 1)
line(1220, 587, 1220, 1240)
text(1300, 602, "聊天响应耗时", 44, ink, 2)
text(1300, 669, "从发送到回复结束，按各组耗时由快到慢排列", 30, muted)
for i, (val, col, name) in enumerate([(c1, teal, "单路"), (c3, blue, "三路并发")]):
    x = 1300 + 534 * i
    line(x, 752, x + 56, 752, col, 8)
    text(x + 75, 752, f"{name}   P95  {val['done']['p95'] / 1000:.2f} 秒", 32, col, 2)
left, right, top, bottom = 1408, 2433, 826, 1125


def X(r):
    return left + (right - left) * r


def Y(ms):
    return bottom - (bottom - top) * (ms - 500) / 1500


for ms in [500, 1000, 1500, 2000]:
    y = Y(ms)
    line(left, y, right, y)
    text(left - 23, y, f"{ms / 1000:.1f}s", 26, muted, 1, "r")
for tick in (0, 0.25, 0.5, 0.75, 0.95):
    text(X(tick), 1160, "P95" if tick == 0.95 else f"{tick:.0%}", 25, muted, 1, "m")
for y in range(top, bottom, 14):
    line(X(0.95), y, X(0.95), y + 7, "#819691", 2)
for load, col in [(3, blue), (1, teal)]:
    values = sorted(r["done"] for r in CHAT if r["load"] == load and r["matched"])
    assert min(values) > 500 and max(values) < 2000
    pts = [(X(0), Y(values[0]))]
    for i, ms in enumerate(values):
        pts.extend([(X(i / len(values)), Y(ms)), (X((i + 1) / len(values)), Y(ms))])
    draw.line(pts, fill=col, width=8, joint="curve")
    py = Y(values[math.ceil(len(values) * 0.95) - 1])
    px = X(0.95)
    draw.ellipse((px - 12, py - 12, px + 12, py + 12), fill=col)
text(1300, 1221, f"关键证据匹配   单路 {ratio(c1)}    ·    三路并发 {ratio(c3)}", 32, ink, 1)
rect(0, 1290, 2560, 1440, "#133D3B")
t = data["latency_ms"]
text(
    100,
    1342,
    f"烽火本地计算 P95     学期研判 {t['学期']['p95']:.2f} ms     /     延毕研判 {t['延毕']['p95']:.2f} ms     /     百人筛查 {t['百人']['p95']:.2f} ms",
    32,
    "#FFFFFF",
    1,
)
text(
    100,
    1397,
    "模拟数据，仅衡量联调规则执行情况。52 例待核实单列。聊天耗时仅统计关键证据匹配的 117 次，另 3 次在输入审核时要求补充信息。",
    26,
    "#C8E3DE",
)
canvas.save(OUT / "烽火专项验收.png", dpi=(160, 160))
canvas.resize((1280, 720), Image.Resampling.LANCZOS).save(OUT / "preview.png")
