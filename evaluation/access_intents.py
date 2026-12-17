"""Additional campus routing checks on alternate development wording. No student lookup or answer grading."""
import argparse
import asyncio
from collections import Counter
import os
from pathlib import Path

from Backend.changfeng.main import Settings
from Backend.performance import measure_turn
from Backend.intent.llm import TextModelRecognizer
from Backend.intent.service import recognize_intent
from Backend.text_model import TextModelClient, TextModelSettings
from .archive import ROOT, digest, require
from .campaign import write_record
from .intent_batch import BASE_MODEL, cohort, request, score

QUESTIONS = (
    ("M01", "张晨的学分修得怎么样，接下来找工作可以考虑什么方向？"),
    ("M02", "帮李欣悦做个面谈提纲，先讲本学期学业，再讲能投的岗位。"),
    ("M03", "查查王宇航这学期考得怎样，同时了解他适合去哪类公司。"),
    ("M04", "刘思琪想找工作，能列出她的成绩表现与可选职位吗？"),
    ("M05", "陈浩然的课程情况与求职进展一起说说。"),
    ("M06", "杨雨桐本学期的课修得如何，有什么工作机会适合她？"),
    ("M01", "请说说张晨的学业与职业规划，给我两条面谈建议。"),
    ("M02", "我想一起看李欣悦的学分完成情况和适合投递的公司。"),
    ("M03", "王宇航的绩点怎么样，找工作时有什么方向值得考虑？"),
    ("M04", "请按学习表现、就业推荐两个方面介绍刘思琪。"),
    ("M05", "陈浩然的求职方向和这学期的学分进度怎样？"),
    ("M06", "杨雨桐学业还有哪些不足？也谈一下她找工作的准备。"),
)


def variants():
    source = {r["id"]: r for r in cohort()}
    rows = [dict(source[key], text=text) for key, text in QUESTIONS]
    require(len({row["text"] for row in rows}) == len(rows), "联合问法重复")
    require(all(r["split"] == "development" and r["topic"] == "联合"
                and r["judge"]["facts"][0].partition(" · ")[0] in r["text"] for r in rows), "对象不一致")
    return rows


async def run(folder):
    require(Settings().env == "dev", "仅限开发模式")
    require(folder.resolve().parent.parent == (ROOT / "var").resolve()
            and not (folder.parent / "SHA256SUMS").exists(), "请在 var 下使用未归档的开发目录")
    rows = variants()
    folder.mkdir(mode=0o700, exist_ok=False)
    config = TextModelSettings(model=BASE_MODEL, reasoning_effort="none")
    client = TextModelClient(config, 24, stage="intent", ollama_num_ctx=32768, ollama_keep_alive=600)
    records = []
    try:
        await client.warmup()
        for i, row in enumerate(rows, 1):
            req = request(dict(row, id=f"joint-alt-{i}"))
            with measure_turn(req.request_id) as metrics:
                result = await recognize_intent(req, model=TextModelRecognizer(client))
            errors = score(row, result)
            item = dict(index=i, errors=errors, status=result.status, path=result.path,
                        rejection=metrics.intent.get("rejection"), calls=len(metrics.calls),
                        route=[t.intent for t in result.tasks])
            records.append(item)
            write_record(folder / "results.json", dict(token=digest([rows, BASE_MODEL]), records=records))
            if errors:
                print(item)
        print(Counter(not r["errors"] for r in records))
    finally:
        await client.aclose()


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    asyncio.run(run(parser.parse_args().folder))
