"""Secondary check across ALL school-term cases with available policy, split by period."""

import tempfile
from pathlib import Path

from app.config import Settings
from app.integrations.fenghuo import LocalFenghuoAdapter
from Backend.fenghuo.screening import Roster, screen
from . import read, save
from .risk import snapshot


def run(rules):
    cases = [c for c in read("risk-cases.json") if c["group"] == "学期" and not c.get("missing_policy")]
    checks = []
    for term in sorted(set(c["period"] for c in cases)):
        group = [c for c in cases if c["period"] == term]
        roster = Roster(
            purpose="risk", rows=[dict(student_id=c["id"], name="示例", data=snapshot(c, rules)) for c in group]
        )
        report = screen(roster, "academic")
        found = {x.ref: x.level for x in report.findings}
        for c in group:
            expected = c["expected"] if c["expected"] in {"high", "medium"} else "unlisted"
            checks.append(dict(id=c["id"], expected=expected, actual=found.get("xh:" + c["id"], "unlisted")))
    save("batch-coverage.json", checks)
    print(len(checks), [x for x in checks if x["expected"] != x["actual"]])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        run(LocalFenghuoAdapter(Settings(_env_file=None, var_dir=Path(d))).active_rules())
