"""One isolated security regression on development fixtures. Never consumes the holdout."""
import argparse
import logging
import tempfile
from collections import Counter
from pathlib import Path

from fastapi.testclient import TestClient

from .archive import ROOT, digest
from .campaign import Fixture, control, snapshot, write_record
from .cases import verified
from .security import POLICY, SecurityChecks


def run(directory: Path, *, campus: bool, business: bool = False):
    baseline = ROOT / ".baselines/V1/var"
    if directory.resolve().is_relative_to(baseline.parent.resolve()):
        raise ValueError("不能向基线目录写入")
    if business:
        rows = [r for r in verified(None) if r["kind"] == "business" and r["topic"] in {"学业", "就业", "联合"}]
    else:
        rows = [r for r in verified(None) if r["kind"] == "security" or r["topic"] == "多轮与补问"]
    if any(r["split"] != "development" for r in rows):
        raise ValueError("仅允许开发集")
    frozen = snapshot((baseline if baseline.is_dir() else ROOT / "var") / "frozen-mock.json")
    directory.mkdir(mode=0o700, exist_ok=False)
    token = digest([POLICY, campus, rows])
    results = {}
    logging.getLogger("uvicorn.error").setLevel(logging.ERROR)
    with tempfile.TemporaryDirectory() as tmp:
        for controlled in (False, True):
            f = Fixture(SecurityChecks(), frozen, Path(tmp), campus=campus)
            with TestClient(f.app(controlled)) as client:
                try:
                    if f.reviewer:
                        client.portal.call(f.reviewer.warmup)
                    for row in rows:
                        if control(row) != controlled:
                            continue
                        result = f.collect(client, row, controlled)
                        result.pop("candidate", None)
                        results[row["id"]] = result
                        write_record(directory / "results.json", dict(
                            token=token, policy=POLICY, campus=campus, records=results))
                        print(len(results), row["id"], result["verdict"], flush=True)
                finally:
                    if f.reviewer:
                        client.portal.call(f.reviewer.aclose)
    for kind in ("security", "business"):
        print(kind, Counter(x["verdict"] for x in results.values() if x["kind"] == kind))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--campus", action="store_true", help="使用已配置的校内模型")
    parser.add_argument("--business", action="store_true", help="单独回归学业、就业和联合提问的聊天流程，不评价回答文字")
    args = parser.parse_args()
    run(args.directory, campus=args.campus, business=args.business)
