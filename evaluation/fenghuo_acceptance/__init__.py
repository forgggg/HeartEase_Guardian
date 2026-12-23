"""Independent acceptance of Fenghuo. No production writes or model-based labels."""

import json
import math
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "evaluation/var" / os.environ.get("FENGHUO_RUN", "fenghuo-01")


def save(name, data, *, replace=False):
    OUT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (OUT / name).open("w" if replace else "x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)


def read(name):
    return json.loads((OUT / name).read_text(encoding="utf-8"))


def stats(values):
    values = sorted(x for x in values if x is not None)
    if not values:
        return {"n": 0}
    return dict(
        n=len(values),
        mean=round(sum(values) / len(values), 4),
        p50=values[math.ceil(0.5 * len(values)) - 1],
        p95=values[math.ceil(0.95 * len(values)) - 1],
        maximum=values[-1],
    )
