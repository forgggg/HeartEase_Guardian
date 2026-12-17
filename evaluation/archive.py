"""Import the frozen 2026-12-15 Mock captures. No backend or model dependencies."""

import csv
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path

from scripts.update_latency_history import HISTORY, build_samples, read_rows
from scripts.update_module_latency import (
    INTENT, METRICS, MODULES, PARALLEL, SERIAL, record, samples, serial_records,
)

ROOT = Path(__file__).resolve().parent
INTENT_HISTORY = HISTORY.with_name("西理长风V1-第五至六批复杂意图20题对照.csv")
# Canonical content hashes pin this importer to the approved historical Mock dataset.
MOCK_SHA = "009850382b994972b632b60a419819d0316a48617d2f905102522225d347c92f"
PLAN_SHA = "40febcd7c75a8ae6961bcd7f7f5a863009329b3bb7a36c4a72668a1fbe3908a9"


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def digest(obj):
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def only(obj, keys):
    return {k: obj[k] for k in keys.split()}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def put(db, table, *values):
    # Reimporting identical data is safe. A changed row never overwrites a baseline.
    cols = db.execute(f"SELECT * FROM {table} LIMIT 0").description
    marks = ",".join("?" for _ in values)
    added = db.execute(f"INSERT INTO {table} VALUES ({marks}) ON CONFLICT DO NOTHING", values)
    if not added.rowcount:
        match = " AND ".join(f"{c[0]} IS ?" for c in cols)
        if not db.execute(f"SELECT 1 FROM {table} WHERE {match}", values).fetchone():
            raise ValueError(f"{table} 已有不同版本，已取消本次导入")


def facts(student, category):
    academic, career = student["academic"], student["career"]
    profile, jobs = career["profile"], career["recruitment"]
    require(career["data_source"] == "mock" and
            str(academic["student_id"]) == profile["student_id"], "Mock 画像不匹配")
    result = {}
    if category in ("学业", "联合"):
        result["academic"] = only(academic,
            "class_name term requested_term period_matches data_as_of average_score gpa "
            "earned_credits expected_credits absence_count failed_courses missing_fields")
    if category in ("就业", "联合"):
        recommendations = []
        for key in ("ranked_jobs", "pending_jobs", "unranked_jobs"):
            for item in jobs[key]:
                match = item.get("match", item)
                recommendations.append({
                    "job": only(match["job"], "job_id title city_id closes_on"),
                    "company": match["company"]["name"], "decision": match["decision"],
                    "missing_fields": match["missing_fields"], "score": item.get("score"),
                    "case_ids": item.get("evidence_case_ids", []),
                })
        result["career"] = {
            **only(career, "as_of dataset_version rule_version"),
            "profile": only(profile, "major degree graduation_year skills certificates preferences"),
            "directions": career["alumni"]["direction_counts"],
            "cases": {k: only(v, "major graduation_year destinations similarity")
                      for k, v in career["alumni"]["cases"].items()},
            "counts": only(jobs, "eligible_company_count eligible_job_count pending_job_count "
                                 "ineligible_job_count"),
            "jobs": recommendations, "advice": career["advice"]["items"],
        }
    require(result, "未知的历史业务分类")
    return result


def model_names(source, ids):
    # No raw logs, request IDs, credentials or prompt text enter the archive.
    path = source / "live.log"
    models = {}
    if path.exists():
        with path.open(encoding="utf-8") as log:
            for line in log:
                if "chat_perf " not in line:
                    continue
                perf = json.loads(line.split("chat_perf ", 1)[1])
                rid = perf["request_id"]
                if rid in ids:
                    require(rid not in models, "模型记录重复")
                    models[rid] = [only(c, "stage model") for c in perf["calls"]]
    return models


def final_message(raw, row):
    events = raw["events"]
    last = events[-1]["data"]
    require(events[-1]["event"] == "done" and last["request_id"] == raw["id"]
            and last["status"] == row["status"], "终态与请求不一致")
    reply = last.get("reply") or {}
    text = reply.get("text") or last.get("notice")
    chunks = [e["data"]["text"] for e in events if e["event"] == "delta"]
    require(text and raw["body"] == text and row["delta"] == len(chunks), "页面正文与终态不一致")
    if row["status"] == "revise":
        require(not chunks and not reply and text == last["notice"], "提示消息与正文混淆")
    else:
        require(chunks and "".join(chunks) == text == reply["text"], "流式片段与完整回答不一致")
    citations = []
    for item in reply.get("citations", []):
        ref = only(item, "type title version locator source_ref")
        ref["source_ref"] = ref["source_ref"].replace(raw["id"], "{request}")
        citations.append(ref)
    require(len(citations) == row["cites"], "引用条数不一致")
    return text, citations


def observation(db, run, seq, row, trial, detail):
    put(db, "observations", run, seq, row["题号"], trial, int(row["核验"] == "通过"), encode(detail))
    for metric in METRICS:
        value = row[metric + "毫秒"]
        if value != "":
            ms = float(value)
            require(math.isfinite(ms) and ms >= 0, "无效耗时")
            put(db, "metrics", run, seq, metric, ms)


def serial(db, batch, source, reference, metrics):
    plan, base, results = [json.loads((source / name).read_text(encoding="utf-8"))
                           for name in ("plan.json", "baseline.json", "results.json")]
    rows = results["rows"]
    with (source / "run.jsonl").open(encoding="utf-8") as f:
        raw = [json.loads(line) for line in f]
    trials = 3 if batch == "原始版" else 1
    ids = {t["id"] for t in raw}
    require(len(raw) == len(plan) == len(rows) == len(ids) == 50 * trials, "记录重复或数量不完整")
    require(digest(base) == MOCK_SHA, "只允许导入本轮已确认的 Mock 快照")
    first_plan = [q for q in plan if q["trial"] == 1]
    require(digest(first_plan) == PLAN_SHA, "历史题目或学生映射不一致")
    lookup = {q["caseId"]: q for q in first_plan}
    categories = {r["题号"]: r["场景"] for r in reference}
    require(list(serial_records(batch, source / "results.json")) == metrics,
            f"{batch} 逐题耗时或核验与历史不一致")
    models = model_names(source, ids)
    run = f"{batch}/{SERIAL}"
    put(db, "runs", run, batch, SERIAL, PLAN_SHA, MOCK_SHA, digest([plan, rows, raw]))
    for seq, (q, r, t) in enumerate(zip(plan, rows, raw), 1):
        case, trial, name = q["caseId"], q["trial"], q["name"]
        require(1 <= trial <= trials and name == lookup[case]["name"] and
                q["message"] == lookup[case]["message"] and q["key"] == f"{case}-{trial}" and
                t["id"] == r["id"] and t["stamp"] == r["time"] and case == r["case"] and
                all(t[k] == q[k] for k in q) and
                all(t[k] == r[k] for k in ("message", "key", "trial", "status")) and
                r["done"] == t["doneMs"] and r["first"] == t.get("firstMs"),
                f"{batch} 第 {seq} 条请求与结果不一致")
        text, refs = final_message(t, r)
        category = categories[case]
        put(db, "cases", case, q["message"], category, "development", "historical", None)
        put(db, "evidence", case, MOCK_SHA, encode(facts(base[name], category)))
        detail = only(r, "actual steps state reason timeout")
        detail["models"] = models.get(t["id"])
        # Pseudonymous alumni keys can contain long digit runs. Exempt only
        # links to a case that actually exists in this frozen Mock snapshot.
        check = encode([text, refs, detail])
        for key in base[name]["career"]["alumni"]["cases"]:
            check = check.replace(":case:" + key + '"', ':case:{mock}"')
        require(not re.search(r"\d{11,}|[\w.]+@[\w.]+|[0-9a-f]{32}|Bearer\s", check),
                "记录含非预期标识，停止入库")
        observation(db, run, seq, record(batch, SERIAL, seq, r), trial, detail)
        put(db, "answers", run, seq, t["stamp"], t["status"], text, encode(refs), r["delta"])


def auxiliary(db, batch, scene, metrics):
    run = f"{batch}/{scene}"
    intent = []
    if scene == INTENT:
        with INTENT_HISTORY.open(encoding="utf-8-sig", newline="") as f:
            intent = list(csv.DictReader(f))
        require(len(intent) == len(metrics), "复杂意图题数不符")
    questions = [only(r, "题号 模拟问句 期望任务") for r in intent] or [r["题号"] for r in metrics]
    put(db, "runs", run, batch, scene, digest(questions), None, digest([metrics, intent]))
    repeats = Counter()
    for i, r in enumerate(metrics, 1):
        case = r["题号"]
        detail = {}
        if scene == INTENT:
            q = intent[i - 1]
            require(q["题号"] == case and q[batch + "核验"] == r["核验"] and
                    math.isclose(float(q[batch + "意图毫秒"]), float(r["意图识别毫秒"]), abs_tol=0.001),
                    f"{batch} {case} 意图记录不一致")
            put(db, "cases", case, q["模拟问句"], "复杂意图", "diagnostic", "historical", q["期望任务"])
            detail = {"tasks": q[batch + "实测任务"], "status": q[batch + "请求状态"],
                      "model_ms": float(q[batch + "模型毫秒"])}
        elif scene == PARALLEL:
            require(db.execute("SELECT 1 FROM first_answers WHERE batch = ? AND case_id = ?",
                               (batch, case)).fetchone(), "并发题目不在该批 50 题内")
        repeats[case] += 1
        observation(db, run, i, r, repeats[case], detail)


def archive(db, sources):
    fields, refs = read_rows(HISTORY)
    batches = [s["label"] for s in build_samples(fields, refs)]
    locations = {name: Path(p) for name, p in sources}
    require(len(sources) == len(locations) and locations.keys() <= set(batches), "批次重复或不在历史中")
    with MODULES.open(encoding="utf-8-sig", newline="") as f:
        metrics = list(csv.DictReader(f))
    samples(metrics)
    version = db.execute("PRAGMA user_version").fetchone()[0]
    require(version in (0, 1), "归档版本不兼容")
    db.execute("PRAGMA foreign_keys = ON")
    with db:
        if version == 0:
            db.executescript("BEGIN IMMEDIATE;\n" + (ROOT / "schema.sql").read_text(encoding="utf-8"))
        else:
            db.execute("BEGIN IMMEDIATE")
        for batch in batches:
            if batch not in locations:
                continue
            subset = [r for r in metrics if r["批次"] == batch]
            serial(db, batch, locations[batch], refs, [r for r in subset if r["场景"] == SERIAL])
            for scene in (INTENT, PARALLEL):
                group = [r for r in subset if r["场景"] == scene]
                if group:
                    auxiliary(db, batch, scene, group)
        require(not db.execute("PRAGMA foreign_key_check").fetchall(), "归档关联不完整")
        require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "归档完整性检查失败")
