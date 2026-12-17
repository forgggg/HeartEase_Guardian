"""Read-only historical summaries. Metric exports never contain questions or answers."""

import csv
import hashlib
import io
import json
import math
import os
from statistics import mean
from tempfile import NamedTemporaryFile

from scripts.update_module_latency import INTENT, SERIAL
from .archive import ROOT, encode, require


def archived_file(folder, relative):
    """Verify an existing file without modifying its sealed manifest."""
    path = folder / relative
    name = str(path.relative_to(folder))
    expected = [line[:64] for line in (folder / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
                if line[64:] == "  " + name]
    require(expected == [hashlib.sha256(path.read_bytes()).hexdigest()], "历史记录校验失败")
    return path


def summaries(db):
    for run, batch, scene in db.execute("SELECT run_id,batch,scenario FROM runs ORDER BY rowid"):
        metric = "意图识别" if scene == INTENT else "整轮"
        rows = db.execute("""
            SELECT o.verified, m.ms
            FROM observations o JOIN metrics m USING(run_id,seq)
            WHERE o.run_id=? AND m.metric=? AND (? != ? OR o.trial=1)
            ORDER BY m.ms
        """, (run, metric, scene, SERIAL)).fetchall()
        values = [r[1] for r in rows]
        yield {
            "批次": batch, "场景": scene, "指标": metric, "样本数": len(rows),
            "历史核验通过": sum(r[0] for r in rows),
            "平均秒": round(mean(values) / 1000, 3),
            "P95秒": round(values[math.ceil(len(rows) * .95) - 1] / 1000, 3),
        }


def timings(db):
    rows = []
    for run, batch, scene, seq, case, trial, ok in db.execute("""
        SELECT run_id,batch,scenario,seq,case_id,trial,verified
        FROM observations JOIN runs USING(run_id) ORDER BY runs.rowid,seq
    """):
        ms = dict(db.execute("SELECT metric,ms FROM metrics WHERE run_id=? AND seq=?", (run, seq)))
        rows.append(dict(批次=batch, 场景=scene, 序号=seq, 题号=case, 重复序号=trial,
                         历史核验通过=bool(ok), 耗时毫秒=ms))
    return rows


def preview(db, summary):
    pairs = {}
    for case, question, category, batch, body, refs, status, duration, passed, detail in db.execute("""
        SELECT case_id,question,category,batch,body,citations_json,status,ms,first_answers.verified,detail_json
        FROM first_answers JOIN cases USING(case_id)
        JOIN observations USING(run_id,seq,case_id)
        JOIN metrics USING(run_id,seq) WHERE metric='整轮'
        ORDER BY first_answers.seq
    """):
        pair = pairs.setdefault(case, dict(question=question, category=category, versions={}))
        pair["versions"][batch] = dict(body=body, citations=len(json.loads(refs)), status=status,
                                       seconds=round(duration / 1000, 3), passed=bool(passed),
                                       reason=json.loads(detail)["reason"])
    data = encode(dict(summary=[r for r in summary if r["场景"] == SERIAL], cases=pairs, order=list(pairs)))
    template = (ROOT / "preview.html").read_text(encoding="utf-8")
    return template.replace("/*ARCHIVE*/", data.replace("<", r"\u003c"))


def save(path, contents):
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", newline="", delete=False) as f:
        f.write(contents)
    os.replace(f.name, path)


def export(db, directory):
    summary = list(summaries(db))
    if not summary:
        raise ValueError("归档内没有历史数据")
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=list(summary[0]))
    writer.writeheader()
    writer.writerows(summary)
    save(directory / "历史指标.csv", "\ufeff" + out.getvalue())
    save(directory / "历史指标.json", encode({"汇总": summary, "明细": timings(db)}))
    save(directory / "历史回答对照.html", preview(db, summary))
