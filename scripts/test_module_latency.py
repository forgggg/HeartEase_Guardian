import csv
import json
from pathlib import Path

import pytest

from scripts.benchmark_parallel import WAVES
from scripts.update_latency_history import HISTORY, read_rows
from scripts.update_module_latency import INTENT, MODULES, PARALLEL, SERIAL, parallel_records, record, samples, update


def test_fixed_panel_excludes_uninvoked_modules_and_matches_overall():
    with MODULES.open(encoding="utf-8-sig", newline="") as f:
        all_rows = list(csv.DictReader(f))
    result = {(r["scene"], r["batch"]): r["metrics"] for r in samples(all_rows)}
    _, overall = read_rows(HISTORY)
    for key in overall[0]:
        if key.endswith("整轮秒"):
            batch = key.removesuffix("整轮秒")
            assert result[SERIAL, batch]["整轮"] == pytest.approx(sorted(float(r[key])*1000 for r in overall), abs=.051)
    assert len(result[SERIAL, "原始版"]["意图识别"]) == 49
    assert len(result[SERIAL, "第六批"]["学海"]) == 35
    assert set(result[INTENT, "第六批"]) == {"意图识别"}
    assert len(result[PARALLEL, "第六批"]["整轮"]) == 60
    assert len(result[PARALLEL, "第五批"]["鹏程"]) == 44


def test_module_history_rejects_invalid_or_incomparable_records(tmp_path):
    path = tmp_path / "history.csv"

    def batch(name):
        return [record(name, INTENT, i, {"case": f"I{i:02d}", "trace": {"intent": i}, "ok": i < 20})
                for i in range(1, 21)]

    assert update(path, batch("甲"))[0]["metrics"]["意图识别"] == list(range(1, 21))
    before = path.read_bytes()
    for extra in [batch("甲"), batch("乙")[:-1]]:
        with pytest.raises(ValueError):
            update(path, extra)
    for k, v in (("意图识别毫秒", "nan"), ("意图识别毫秒", ""), ("题号", "I03"), ("核验", "")):
        extra = batch("乙")
        extra[0][k] = v
        with pytest.raises(ValueError):
            update(path, extra)
    assert path.read_bytes() == before


def test_two_parallel_runs_must_be_distinct_and_overlap(tmp_path):
    _, reference = read_rows(HISTORY)
    expected = json.loads(Path(__file__).with_name("parallel_expected.json").read_text())
    assert set(expected) == {case for wave in WAVES for case in wave}

    def generate(n, skew):
        folder = tmp_path / str(n)
        folder.mkdir(exist_ok=True)
        (folder/"plan.json").write_text(json.dumps([dict(caseId=r["题号"], message=r["模拟问句"]) for r in reference]))
        with (folder/"parallel.jsonl").open("w") as requests, (folder/"timing-live.jsonl").open("w") as spans:
            for wave, cases in enumerate(WAVES, 1):
                for account, case in enumerate(cases):
                    rid = f"{n}-{wave}-{account}"
                    r = dict(wave=wave, account=account, case=case, id=rid, start=wave + skew*account,
                             first=100, done=500, ok=True)
                    requests.write(json.dumps(r) + "\n")
                    for _ in range(2):
                        spans.write(json.dumps(dict(request_id=rid, module="input_review", start_ns=0, end_ns=10**6)) + "\n")
        return folder

    first, second = generate(1, 0), generate(2, 0)
    parsed = list(parallel_records("复测", [first, second]))
    assert len(parsed) == 60 and all(r["输入审核毫秒"] == "2.0" and not r["鹏程毫秒"] for r in parsed)
    with pytest.raises(ValueError, match="重复"):
        list(parallel_records("复测", [first, first]))
    with pytest.raises(ValueError, match="未同时"):
        list(parallel_records("复测", [first, generate(2, 1)]))
