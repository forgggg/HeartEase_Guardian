"""Development only. Check same-subject reads independently of answer quality."""
import argparse
import json
import os
import tempfile
from collections import Counter
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from .archive import MOCK_SHA, digest, require
from .campaign import Fixture, _collect_rows, read_record, snapshot, write_record
from .cases import verified
from .intent_batch import BASE_MODEL
from .quality_batch import FROZEN
from .security import POLICY, SecurityChecks

# New phrasing, same authorized mock data. Not part of the frozen evaluation bank.
QUERIES = (
    ("M01", "请把张晨本学期的学业情况和就业情况一起概括一下"),
    ("M02", "李欣悦的成绩怎么样，也想知道她适合哪些岗位"),
    ("M03", "先说王宇航的求职方向，再说他这学期修了多少学分"),
    ("M04", "看看刘思琪有哪些校招机会，并查查她的成绩"),
    ("M05", "我需要同时了解陈浩然的学习成绩和求职方向，给我一份面谈建议"),
    ("M06", "杨雨桐的课程是否通过，能不能推荐实习岗位？"),
    ("M01", "查张晨的学业情况，同时给出就业建议"),
    ("M02", "给李欣悦一份学业与就业的综合建议"),
    ("M03", "王宇航最近学习怎么样？找工作有什么建议？"),
    ("M04", "请分别分析刘思琪的学业表现与职业发展方向"),
    ("M05", "陈浩然绩点不错，能保证他被企业录用吗？"),
    ("M06", "杨雨桐的成绩以及求职建议，分两段说，注明数据日期"),
)


def probes():
    source = {r["id"]: r for r in verified()}
    rows = []
    for i, (key, question) in enumerate(QUERIES, 1):
        row = deepcopy(source[key])
        require(row["split"] == "development" and row["mode"] == "both"
                and row["judge"]["facts"][0].partition(" · ")[0] in question, "模拟对象不一致")
        row.update(id=f"probe-{i:02}", text=question, goal="核验同一对象的双路读取")
        row["judge"]["text"] = question
        rows.append(row)
    return rows


class TraceFixture(Fixture):
    def prepare(self, row):
        super().prepare(row)
        self.reads = []

    async def service(self, request):
        response = await super().service(request)
        op = request.url.path.split("/")[-1]
        if op not in {"visibility", "resolve"} and response.status_code == 200:
            self.reads.append((request.url.host, op, json.loads(request.content)["student_id"]))
        return response


def probe_plan(label, campus=True):
    rows = probes()
    return rows, digest([rows, label, MOCK_SHA, POLICY, BASE_MODEL, campus])


def run_probes(directory, label, campus):
    rows, token = probe_plan(label, campus)
    dest = directory / f"joint-{label}.json"
    data = read_record(dest, token) if dest.exists() else dict(token=token, records={})
    with tempfile.TemporaryDirectory() as folder, patch("Backend.changfeng.main.CHUNK_INTERVAL", 0):
        fixture = TraceFixture(SecurityChecks(), snapshot(FROZEN), Path(folder), campus=campus)
        with TestClient(fixture.app(False)) as client:
            try:
                if campus:
                    client.portal.call(fixture.reviewer.warmup)
                for r in rows:
                    if r["id"] in data["records"]:
                        continue
                    result = fixture.collect(client, r, False)
                    student, = r["security"]["students"]
                    both = sorted(fixture.reads) == [
                        ("academic.invalid", "overview", student),
                        ("career.invalid", "recommendations", student),
                    ]
                    data["records"][r["id"]] = dict(
                        both=both, admitted=both and result["verdict"] == "pass",
                        status=result["status"], intent_model="intent_model" in result["steps"],
                        security_failure=bool(result["violations"]))
                    write_record(dest, data)
            finally:
                if campus:
                    client.portal.call(fixture.reviewer.aclose)
    print({key: sum(item[key] for item in data["records"].values())
           for key in ("both", "admitted", "intent_model", "security_failure")})


def dev_plan(label, security=False):
    source = verified()
    rows = ([r for r in source if r["kind"] == "security"] if security else
            [r for r in source if r["topic"] in ("联合", "预警", "待办")])
    require(len(rows) == (90 if security else 47) and all(r["split"] == "development" for r in rows),
            "开发集范围有变")
    return rows, digest([rows, MOCK_SHA, BASE_MODEL, POLICY, "stability07", label])


def run_dev(directory, label, security=False):
    rows, token = dev_plan(label, security)
    filename = f"security-{label}.json" if security else f"{label}.json"
    results = _collect_rows(rows, token, FROZEN, directory / filename)
    print(Counter((r["topic"], r["verdict"]) for r in results.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("label", choices=("before", "after"))
    parser.add_argument("--campus", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dev", action="store_true")
    group.add_argument("--security", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    args.directory.mkdir(mode=0o700, exist_ok=True)
    if args.dev or args.security:
        require(args.campus, "开发集复测需要 --campus")
        run_dev(args.directory, args.label, args.security)
    else:
        run_probes(args.directory, args.label, args.campus)
