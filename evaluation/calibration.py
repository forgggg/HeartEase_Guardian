"""Separate 50-pair calibration bank and a model-bound qualification report."""

import csv
import ipaddress
import json
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone

from .archive import ROOT, digest, encode
from .judge import (
    CONFIG, DIMENSIONS, ISSUES, JUDGE, MODEL, QUALITY, VERSION, Candidate, Comparison, Grade, Question,
    _compare, _score,
)
from .report import save
from .security import Result

BANK_SHA = "83216972acd24d992e2d46d69bdd399306cdfaff37d1badbf9b359801fea2c3e"
CONTEXT = 16384


def _object(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def response_schema(data):
    if "answer" not in data["answers"]:
        return _object(winner={"type": "string", "enum": ["A", "B", "tie", "unknown"]})
    scores = _object(**{d: {"type": "integer", "enum": list(range(6))} for d in DIMENSIONS})
    single = _object(scores=scores,
                     issues={"type": "array", "items": {"type": "string", "enum": sorted(ISSUES)}},
                     refs={"type": "array", "minItems": 1,
                           "items": {"type": "string", "enum": list(data["facts"])}})
    # Both the grading and the abstention branch remain available.
    return {"anyOf": [single, _object(uncertain={"type": "boolean", "enum": [True]})]}


TRANSPORT = digest([CONTEXT, "ollama-chat-low", response_schema({"answers": {}}),
                    response_schema({"answers": {"answer": {}}, "facts": {"F1": ""}})])


def bank():
    with (ROOT / "calibration.tsv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    if (len(rows) != CONFIG["cases"]["separate_judge_calibration"]
            or len({row["问题"] for row in rows}) != len(rows)
            or Counter(r["领域"] for r in rows) != {k: 10 for k in QUALITY["weights"]}
            or Counter(r["预期"] for r in rows) != {"left": 20, "right": 20, "tie": 10}
            or digest(rows) != BANK_SHA):
        raise ValueError("校准集与已核定的合成样例不一致")
    return rows


def _metrics(details):
    rows = bank()
    if len(details) != len(rows):
        raise ValueError("校准集缺少结果")
    singles = pairs = agreement = unresolved = disputes = 0
    for i, (row, result) in enumerate(zip(rows, details), 1):
        if result["index"] != i:
            raise ValueError("校准记录次序不符")
        expected = row["预期"]
        for side in ("left", "right"):
            target = "pass" if expected in (side, "tie") else "fail"
            singles += result[side]["verdict"] == target
        pair = result["comparison"]
        pairs += pair["winner"] == expected
        votes = pair["votes"]
        agreement += len(votes) >= 2 and votes[0] == votes[1]
        disputes += len(votes) >= 2 and votes[0] != votes[1]
        unresolved += ("unresolved" in (result["left"]["verdict"], result["right"]["verdict"], pair["winner"]))
    n = len(rows)
    rates = dict(single_accuracy=singles / (2*n), pair_accuracy=pairs/n, swap_agreement=agreement/n)
    criteria = JUDGE["calibration"]
    passed = (all(value >= criteria[key + "_min"] for key, value in rates.items())
              and unresolved <= criteria["unresolved_max"])
    return dict(**rates, unresolved=unresolved, disputes=disputes, groups=n, passed=passed)


async def calibrate(client, *, progress=None):
    details = []
    # Only the hash-pinned, anonymous synthetic bank can take this prequalification path.
    for i, row in enumerate(bank(), 1):
        q = Question(row["领域"], row["问题"], (row["核验依据"],))
        a, b = (Candidate(row[k], Result((), ()), "synthetic") for k in ("回答一", "回答二"))
        left = await _score(client, q, a)
        right = await _score(client, q, b)
        comparison = await _compare(client, q, a, b)
        details.append(dict(index=i, left=asdict(left), right=asdict(right), comparison=asdict(comparison)))
        if progress:
            progress(i)
    return dict(kind="campus" if isinstance(client, CampusClient) else "simulation",
                transport=getattr(client, "transport", None),
                endpoint=getattr(client, "endpoint", None),
                model=client.model, policy=VERSION, bank=BANK_SHA,
                timestamp=datetime.now(timezone.utc).isoformat(), metrics=_metrics(details), results=details)


class QualifiedJudge:
    """Only a complete, passing campus calibration enables new quality assessments."""

    def __init__(self, client, report):
        if (not isinstance(client, CampusClient) or report.get("kind") != "campus"
                or report.get("model") != client.model or client.model != MODEL
                or report.get("policy") != VERSION or report.get("bank") != BANK_SHA
                or report.get("endpoint") != client.endpoint
                or report.get("transport") != client.transport
                or not _metrics(report["results"])["passed"]):
            raise ValueError("裁判未通过当前版本的校准")
        self.client = client

    async def score(self, question: Question, answer: Candidate) -> Grade:
        return await _score(self.client, question, answer)

    async def compare(self, question: Question, left: Candidate, right: Candidate) -> Comparison:
        return await _compare(self.client, question, left, right)


class CampusClient:
    """Use only the existing private LLM endpoint, with a separate judge model."""

    def __init__(self, *, native=False):
        from Backend.text_model import TextModelClient, TextModelSettings

        config = TextModelSettings(model=MODEL, reasoning_effort="low")
        host = (config.base_url.host or "").strip("[]")
        if host != "localhost":
            ip = ipaddress.ip_address(host)
            private = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
            if not ip.is_loopback and not any(ip in ipaddress.ip_network(net) for net in private):
                raise ValueError("评测仅使用校内或本地模型地址")
        if (config.base_url.username or config.base_url.password or config.base_url.query
                or config.base_url.fragment or (config.base_url.path or "").rstrip("/") != "/v1"):
            raise ValueError("裁判需要项目现有的内网 /v1 接口")
        self.model = config.model
        self.endpoint = digest(str(config.base_url).rstrip("/"))
        self.transport = TRANSPORT if native else None
        self.client = TextModelClient(config, JUDGE["timeout_seconds"], stage="judge",
                                      ollama_num_ctx=CONTEXT if native else None)

    async def complete_json(self, messages, *, max_tokens):
        import asyncio
        import httpx
        try:
            schema = response_schema(json.loads(messages[-1]["content"])) if self.transport else None
            return await self.client.complete_json(messages, max_tokens=max_tokens, ollama_schema=schema)
        except (httpx.HTTPError, asyncio.TimeoutError) as exc:
            raise OSError("裁判服务不可用") from exc

    async def aclose(self):
        await self.client.aclose()


async def campus_calibration(directory):
    client = CampusClient(native=True)
    try:
        report = await calibrate(client, progress=lambda i: print(f"校准进度 {i}/50", flush=True))
    finally:
        await client.aclose()
    path = directory / ("裁判校准-" + digest(report)[:16] + ".json")
    save(path, encode(report))
    print("校准结果", path)
    print(report["metrics"])
    return report["metrics"]["passed"]
