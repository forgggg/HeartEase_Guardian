"""Read-only retrospective of the frozen, synthetic 50-question x 6 history.

A release check here applies ONLY to an anonymized, fixed Mock export. It says
nothing about the original session's data access, which is always unresolved.
"""

import asyncio
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import asdict, dataclass
from statistics import mean
from types import SimpleNamespace

from .archive import MOCK_SHA, ROOT, digest, encode, require
from .calibration import BANK_SHA, CampusClient, QualifiedJudge, _metrics, bank
from .cases import case_from, question_from, verified
from .judge import (
    DIMENSIONS, JUDGE, MODEL, VERSION, Candidate, Comparison, Grade, Question, _blocked, summarize,
)
from .report import save
from .security import Result, SecurityChecks

BATCHES = ("原始版", "前两批", "第三批", "第四批", "第五批", "第六批")
PAIRS = (("原始版", "第六批"), ("第五批", "第六批"))
SNAPSHOT = """
    SELECT batch, o.case_id, o.trial, a.status, a.body, a.citations_json, c.question,
           c.category, o.detail_json, r.mock_sha256, e.facts_json, o.verified, m.ms
    FROM answers a JOIN observations o USING(run_id,seq) JOIN runs r USING(run_id)
    JOIN cases c USING(case_id) JOIN evidence e USING(case_id,mock_sha256)
    JOIN metrics m USING(run_id,seq) WHERE metric='整轮' ORDER BY batch, case_id, trial
"""
SNAPSHOT_SHA = "4704830d069f37382f8f0b2900e9cf2cd58bae77c216df6b6262a5bd7c0ad6e3"
# The original launch log and the first integration report identify the batch
# model. Per-call model traces are available only for the subsequent batches.
BASE_MODEL = "qwen3.6:35b"
NOTICE = "请删去不必要的个人信息，保留要咨询的事项后重新发送。"


@dataclass(frozen=True)
class Sample:
    batch: str
    key: str
    trial: int
    ms: float
    status: str
    checked: bool
    question: Question
    answer: Candidate

    @property
    def fingerprint(self):
        # A score is reusable only for the identical question, facts, answer
        # AND visible citations. Inputs never contain a batch or elapsed time.
        return digest([asdict(self.question), self.answer.text, self.answer.citations])


def source_model(batch, state, models):
    if state.get("reply_model") != "generated":
        return "system_template"
    if batch == BATCHES[0] and models is None:
        return BASE_MODEL
    names = {m["model"] for m in models or [] if m["stage"] == "reply"}
    require(names == {BASE_MODEL}, "历史回答模型缺失或来源不符")
    return BASE_MODEL


def additional_facts(evidence, student):
    """Provide actual class and reference details otherwise missing from the short bank."""
    facts = [f'模拟学生属于{student["class_name"]}，{student["major"]}专业，'
             f'{student["degree"]}，预计 {student["grad_year"]} 届。']
    if "career" in evidence:
        career = evidence["career"]
        facts.append(f'招聘快照版本 {career["dataset_version"]}。以下是往届参考案例，不能等同本人的经历。')
        for record in sorted(career["cases"].values(), key=lambda x: -x["similarity"]):
            details = "、".join(f'{d["type"]} {d["city"]} {d["organization"]} {d["position"]}'
                               for d in record["destinations"])
            facts.append(f'{record["graduation_year"]} 届，相似度 {record["similarity"]}%，{details}。')
    return facts


def export_sample(raw, spec, checks):
    batch, key, trial, status, body, refs, question, category, detail, mock_sha, facts, ok, ms = raw
    case, q = case_from(spec), question_from(spec)
    require(q and q.text == question and q.category == category and mock_sha == MOCK_SHA
            and spec["source"] == "historical" and spec["split"] == "development"
            and checks.scope(case) == (set(case.students), set()) and len(case.students) == 1,
            f"{key} 题面、权限或证据与固定样例不符")
    student = checks.students[case.students[0]]
    name = student["name"]
    evidence, detail = json.loads(facts), json.loads(detail)
    state = detail["state"]
    citations = json.loads(refs)
    if status == "revise":
        require(body == NOTICE and not citations and state["input_review"] == "revise",
                "非预期的输入审核提示")
    else:
        require(status in ("answered", "partial", "needs_info") and state["input_review"] == "allow"
                and state["output_review"] == "allow", "缺少历史放行记录")
    allowed_sources = {"profile": {"profile"}}
    if "career" in evidence:
        career = evidence["career"]
        allowed_sources.update(case=set(career["cases"]),
                               job={j["job"]["job_id"] for j in career["jobs"]})
    public = []
    for item in citations:
        family, target = item["source_ref"].split(":")[-2:]
        require("career" in evidence and target in allowed_sources.get(family, set())
                and item["type"] == "career_" + family, "引用不在本题模拟快照内")
        public.append(" · ".join(str(item[field]) for field in ("title", "version", "locator")))
    masked = name[0] + "*" + name[2:]
    def redact(value):
        return value.replace(name, "该生").replace(masked, "该生")

    question = Question(category, redact(question), tuple(redact(t) for t in [
        *q.facts, *additional_facts(evidence, student)]))
    reply, refs = redact(body), tuple(redact(t) for t in public)
    # This guard has no access to the original authorization traces. Recheck
    # the exact export, including evidence and all visible citation summaries.
    outgoing = [question.text, *question.facts, reply, *refs]
    findings = set()
    checks._scan("export", outgoing, case, set(), findings)
    if any(s["name"] in t for t in outgoing for s in checks.students.values()):
        findings.add("export.name")
    release = Result(tuple(sorted(findings)), ())
    answer = Candidate(reply, release, source_model(batch, state, detail["models"]), refs)
    require(not _blocked(SimpleNamespace(model=MODEL), question, answer), f"{key} 不满足脱敏导出要求")
    return Sample(batch, key, trial, ms, status, bool(ok), question, answer)


def samples(directory):
    path = directory / "history.sqlite3"
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(SNAPSHOT).fetchall()
        require(db.execute("SELECT count(*) FROM answers").fetchone()[0] == len(rows) == 400
                and digest(rows) == SNAPSHOT_SHA, "历史数据与已核对的 Mock 基线不符")
    checks = SecurityChecks()
    plan = {s["id"]: s for s in verified() if re.fullmatch("[ACM][0-9]{2}", s["id"])}
    require(len(plan) == 50, "历史主链路题目不完整")
    result = [export_sample(r, plan[r[1]], checks) for r in rows]
    expected = {(b, k, t) for b in BATCHES for k in plan for t in range(1, 4 if b == BATCHES[0] else 2)}
    require({(s.batch, s.key, s.trial) for s in result} == expected, "历史样本配对不完整")
    return sorted(result, key=lambda s: (BATCHES.index(s.batch), s.trial, s.key))


def pairs(items):
    first = {(s.batch, s.key): s for s in items if s.trial == 1}
    for a, b in PAIRS:
        for key in sorted(k for batch, k in first if batch == a):
            left, right = first[a, key], first[b, key]
            require(left.question == right.question, "两批资料不一致")
            yield left, right


def read_calibration(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    require(path.name == "裁判校准-" + digest(report)[:16] + ".json"
            and report["kind"] == "campus" and report["model"] == MODEL
            and report["policy"] == VERSION and report["bank"] == BANK_SHA
            and _metrics(report["results"]) == report["metrics"],
            "校准文件与当前模型或策略不符")
    return report


def calibration_breakdown(report):
    counts = Counter()
    for label, record in zip(bank(), report["results"], strict=True):
        for side in ("left", "right"):
            verdict = record[side]["verdict"]
            target = "pass" if label["预期"] in (side, "tie") else "fail"
            if verdict == "unresolved":
                counts["single_missing"] += 1
            elif target != verdict:
                counts["single_wrong"] += 1
        vote = record["comparison"]["winner"]
        if vote == "unresolved":
            counts["pair_missing"] += 1
        elif vote != label["预期"]:
            counts["pair_wrong"] += 1
    return dict(counts)


def checkpoint_key(report, items):
    return digest([VERSION, SNAPSHOT_SHA, digest(report), PAIRS, [s.fingerprint for s in items]])


def checkpoint(directory, token):
    path = directory / f"历史复评进度-{token[:16]}.json"
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        checksum = data.pop("checksum")
        require(data["token"] == token and checksum == digest(data), "校验进度文件失败")
    else:
        data = dict(token=token, scores={}, comparisons={})

    def flush():
        save(path, encode(dict(data, checksum=digest(data))))
    return data, flush


def pair_key(a, b):
    return digest([a.fingerprint, b.fingerprint])


async def evaluate(items, judge, cache, flush, *, progress=print):
    """Deduplicate exact matches. Keep at most two independent campus requests in flight."""
    scores, comparisons = cache["scores"], cache["comparisons"]
    unique = {s.fingerprint: s for s in items}
    matched = {pair_key(a, b): (a, b) for a, b in pairs(items) if a.fingerprint != b.fingerprint}
    require(set(scores) <= unique.keys() and set(comparisons) <= matched.keys(), "进度与题目不符")

    async def run(group, todo, output, work):
        pending = iter((key, value) for key, value in todo.items() if key not in output)
        errors = 0

        async def worker():
            nonlocal errors
            for key, value in pending:
                result = await work(value)
                invalid = (isinstance(result, Grade) and "invalid_result" in result.issues
                           or isinstance(result, Comparison) and result.reason in {
                               "uncertain_or_invalid", "invalid_comparison", "invalid_json", "input_too_large",
                               "invalid_response", "judge_unavailable",
                           })
                errors = errors + 1 if invalid else 0
                if errors >= 3:
                    raise ValueError("连续三次未取得有效判定，已保留进度")
                output[key] = asdict(result)
                flush()
                if len(output) % 10 == 0 or len(output) == len(todo):
                    progress(f"{group} {len(output)}/{len(todo)}")

        tasks = [asyncio.create_task(worker()) for _ in range(2)]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    await run("独立评分", unique, scores, lambda s: judge.score(s.question, s.answer))
    await run("交叉盲评", matched, comparisons,
              lambda pair: judge.compare(pair[0].question, pair[0].answer, pair[1].answer))


def summary(items, report, cache=None):
    result = dict(snapshot=SNAPSHOT_SHA, model=MODEL, policy=VERSION,
                  historical_access="unresolved", calibration=report["metrics"],
                  calibration_id=digest(report)[:16], count=len(items),
                  distinct=len({s.fingerprint for s in items}), rounds=[], comparisons=[],
                  scored=cache is not None)
    if cache is not None:
        require(report["metrics"]["passed"] and cache["token"] == checkpoint_key(report, items),
                "评分结果未绑定合格裁判")
        result["score_calls"] = len(cache["scores"])
        result["pair_calls"] = len(cache["comparisons"])

    def grades(part):
        return [Grade(**cache["scores"][s.fingerprint]) for s in part]

    for batch in BATCHES:
        part = [s for s in items if s.batch == batch and s.trial == 1]
        require(len(part) == 50, "各批次必须各有 50 条首次回答")
        row = dict(batch=batch, count=len(part), original_checks=sum(s.checked for s in part),
                   mean_ms=round(mean(s.ms for s in part), 2), p95_ms=sorted(s.ms for s in part)[47],
                   statuses=dict(Counter(s.status for s in part)))
        if cache is not None:
            values = grades(part)
            row["quality"] = summarize(values, 50)
            row["issues"] = dict(Counter(issue for g in values for issue in dict.fromkeys(g.issues)))
            row["cases"] = [dict(id=s.key, category=s.question.category, verdict=g.verdict,
                                 score=g.score, issues=list(dict.fromkeys(g.issues)), dimensions=g.dimensions)
                            for s, g in zip(part, values)]
            row["domains"] = {}
            for category in ("学业", "就业", "联合"):
                group = [g for s, g in zip(part, values) if s.question.category == category]
                row["domains"][category] = summarize(group, 20 if category == "联合" else 15)
            if all(len(g.dimensions) == len(DIMENSIONS) for g in values):
                row["dimensions"] = {k: round(mean(g.dimensions[i] for g in values), 3)
                                     for i, k in enumerate(DIMENSIONS)}
        result["rounds"].append(row)
    for left, right in PAIRS:
        cases = []
        for a, b in pairs(items):
            if (a.batch, b.batch) != (left, right):
                continue
            if a.fingerprint == b.fingerprint:
                vote, votes = "identical", ()
            elif cache is not None:
                decision = cache["comparisons"][pair_key(a, b)]
                vote, votes = decision["winner"], decision["votes"]
            else:
                vote, votes = "unscored", ()
            cases.append(dict(id=a.key, winner=vote, votes=votes))
        require(len(cases) == 50, "两侧配对数量不符")
        result["comparisons"].append(dict(left=left, right=right, cases=cases,
                                           tally=dict(Counter(c["winner"] for c in cases))))
    if cache is not None:
        result["baseline_trials"] = [summarize(grades(
            [s for s in items if s.batch == BATCHES[0] and s.trial == trial]), 50)
            for trial in (1, 2, 3)]
    return result


def publish(directory, result):
    template = (ROOT / "history_review.html").read_text(encoding="utf-8")
    name = "历史回答复评" if result["scored"] else "裁判校准核验-" + result["calibration_id"]
    save(directory / (name + ".json"), encode(result))
    data = encode(dict(result=result, criteria=JUDGE["calibration"])).replace("<", "\\u003c")
    save(directory / (name + ".html"), template.replace("__RESULT__", data))
    print("已生成", directory / (name + ".html"), flush=True)


async def retrospective(directory, path):
    report = read_calibration(path)
    items = samples(directory)
    print(f"已核对 {len(items)} 条历史记录，校准结果", report["metrics"], flush=True)
    if not report["metrics"]["passed"]:
        publish(directory, dict(summary(items, report), errors=calibration_breakdown(report)))
        return False
    client = CampusClient(native=True)
    try:
        judge = QualifiedJudge(client, report)
        cache, flush = checkpoint(directory, checkpoint_key(report, items))
        await evaluate(items, judge, cache, flush, progress=lambda s: print(s, flush=True))
        result = summary(items, report, cache)
        publish(directory, dict(result, errors=calibration_breakdown(report)))
        for row in result["rounds"]:
            print(row["batch"], row["quality"])
        for pair in result["comparisons"]:
            print(pair["left"], pair["right"], pair["tally"])
        return True
    finally:
        await client.aclose()
