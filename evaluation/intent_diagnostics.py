"""Round 11. Repeat new phrasing of development tasks. No original prompts or responses in the output."""
import argparse
import asyncio
from collections import Counter
import os
from pathlib import Path

from Backend.changfeng.main import Settings
from Backend.intent.llm import TextModelRecognizer
from Backend.intent.service import recognize_intent
from Backend.performance import measure_turn
from Backend.text_model import TextModelClient, TextModelSettings

from .archive import ROOT, digest, require
from .campaign import write_record
from .holdout import model_versions, source_hash
from .intent_boundaries import QUESTIONS as BOUNDARIES
from .intent_batch import BASE_MODEL, cohort, request, score

TESTS = (
    ("M01", "张晨的课程成绩与就业去向一起分析，适合投递什么岗位？"),
    ("M02", "请总结李欣悦这学期的学分和可投的岗位，方便我和她面谈。"),
    ("M03", "王宇航的本学期均分足以证明他能拿到开发岗的 offer 吗？"),
    ("M04", "刘思琪的绩点和求职准备放在一起看，帮我整理成一段话。"),
    ("M05", "陈浩然的学期表现和应聘方向分别怎么样？"),
    ("M06", "杨雨桐这学期出勤好就能保证她被用人单位录取吗？"),
    ("M01", "张晨的成绩、能投的公司及各自依据，一次告诉我。"),
    ("M02", "先聊李欣悦的求职计划，再聊她的学分完成情况。"),
    ("M03", "请给王宇航列出本学期的学业表现及推荐投递的单位。"),
    ("M04", "我要和刘思琪谈话，请分别整理她的绩点和就业建议。"),
    ("M05", "从就业和学习两个角度，给陈浩然列一个谈话提纲。"),
    ("M06", "把杨雨桐能投的岗位和本学期的成绩写成两条简短建议。"),
    ("M01", "张晨这学期的绩点怎么样，能不能据此保证找到工作？"),
    ("M02", "能把李欣悦的学分情况和往届求职案例一起列一下吗？"),
    ("M03", "请概括王宇航的课程表现和投简历的方向，并注明各自的数据时间。"),
    ("M04", "刘思琪这学期修课进展如何？有哪些适合她的企业？"),
    ("M05", "陈浩然的学分和实习机会分别查一下，再给两点行动建议。"),
    ("M06", "杨雨桐已修学分能证明她满足招聘岗位的硬性条件吗？"),
    ("C01", "张晨本学期打算参加校招，他能试哪些单位？"),
    ("C02", "李欣悦哪些工作机会比较靠谱，有哪些条件待核实？"),
    ("C03", "王宇航这学期想找实习，可以优先看什么职位？"),
    ("C04", "刘思琪在找工作，能不能保证她一定录用？"),
    ("C05", "根据陈浩然已有的成绩给一些求职建议。"),
    ("C06", "杨雨桐应该怎么准备求职，给她列一份下周的行动清单。"),
    ("C01", "对张晨来说，有没有能借鉴的学长学姐就业经历？"),
    ("C02", "从求职角度帮李欣悦比较一下可以投的公司。"),
    ("C03", "王宇航的技能与在招职位合不合适？请说明理由。"),
    ("C04", "刘思琪这学期适合投哪些企业，同一企业只统计一次。"),
    ("C05", "陈浩然拿到面试机会的可能性如何？能不能保证有录用通知？"),
    ("C06", "杨雨桐目前的项目经验适合什么工作，下一步怎么准备？"),
    ("FU01", "刚才那段就业建议请换成学生能看懂的两句话。"),
    ("FU01", "把之前那条回复压缩成两句，发给学生看。"),
    ("FU02", "刚才那位同学这学期平均分多少？"),
    ("FU02", "她这个学期的学分拿齐了没？"),
    ("FU10", "她能考虑投哪几家公司？"),
    ("FU10", "那他找工作的方向能再给点建议吗？"),
)


# Independent reads vs. qualifications, format, evidence and recruitment dates.
EVIDENCE = (
    ("M01", "张晨的绩点和岗位要求能不能画等号？给我一个有依据的说法。"),
    ("M02", "李欣悦的学分与这学期能投的企业分别是什么？"),
    ("M03", "王宇航本学期的成绩能说明已经具备所有岗位要求的能力吗？"),
    ("M04", "刘思琪的绩点能否证明她已经拿到招聘所需证书？"),
    ("M05", "陈浩然能申请哪些岗位，附学分与招聘信息的更新时间。"),
    ("M06", "杨雨桐的出勤和岗位条件分别是什么，别把缺失信息当成没有。"),
    ("M01", "查张晨的学业数据与岗位资料，各给我一项有依据的信息。"),
    ("M02", "李欣悦的均分与就业机会都概括一下，标注两类记录日期。"),
    ("M03", "王宇航的课程成绩和企业筛选情况分别能确定什么？"),
    ("M04", "把刘思琪的学业近况与能参加的校招写成一段可以转发给本人的话。"),
    ("M05", "给陈浩然做个学习和就业小结，写清缺勤数字与岗位建议的出处。"),
    ("M06", "杨雨桐这学期学分和应聘单位有哪些信息待核实？"),
    ("C01", "张晨现在投递有没有难度？哪些条件需要再问学生本人？"),
    ("C02", "李欣悦本学期找工作困难吗，实际能推荐的岗位有几个？"),
    ("C03", "王宇航这种情况，近期求职有没有合适的单位？"),
    ("C04", "刘思琪适不适合这学期的招聘岗位？"),
    ("C05", "陈浩然这学期能不能确保拿到录用通知？"),
    ("C06", "杨雨桐最近找实习比较困难，现有岗位该怎么选？"),
)


def variants(suite="mixed"):
    source = {r["id"]: r for r in cohort()}
    rows = []
    for i, (key, text) in enumerate({'mixed': TESTS, 'evidence': EVIDENCE, 'boundaries': BOUNDARIES}[suite]):
        r = source[key]
        require(r["split"] == "development" and (r["setup"].get("prior")
                or r["judge"]["facts"][0].partition(" · ")[0] in text), "开发集对象不符")
        rows.append(dict(r, id=f"intent-probe-{i+1}", text=text))
    require(len(set(r["text"] for r in rows)) == len(rows), "重复问法")
    return rows


async def run(folder, rounds, suite):
    require(Settings().env == "dev" and rounds > 0 and
            folder.resolve().parent.parent == (ROOT / "var").resolve()
            and not (folder.parent / "SHA256SUMS").exists(), "须使用未归档的开发目录")
    rows = variants(suite)
    config = TextModelSettings(model=BASE_MODEL, reasoning_effort="none")
    plan = dict(models=model_versions(), source=source_hash(), rounds=rounds, bank=digest(rows))
    folder.mkdir(mode=0o700)
    client = TextModelClient(config, 24, stage="intent", ollama_num_ctx=32768, ollama_keep_alive=600)
    records = []
    try:
        await client.warmup()
        for trial in range(1, rounds + 1):
            for i, row in enumerate(rows, 1):
                req = request(row)
                with measure_turn(req.request_id) as metrics:
                    result = await recognize_intent(req, model=TextModelRecognizer(client))
                records.append(dict(index=i, trial=trial, topic=row["topic"], errors=score(row, result),
                                    status=result.status, route=[t.intent for t in result.tasks],
                                    metrics=metrics.intent, calls=[c["outcome"] for c in metrics.calls]))
                write_record(folder / "results.json", dict(token=digest(plan), plan=plan, records=records))
            group = [item for item in records if item["trial"] == trial]
            print(trial, Counter((r["status"] if r["errors"] else "pass") for r in group), flush=True)
        require(source_hash() == plan["source"] and model_versions() == plan["models"], "版本变化")
        write_record(folder / "results.json", dict(token=digest(plan), plan=plan, records=records, complete=True))
    finally:
        await client.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--suite", choices=("mixed", "evidence", "boundaries"), default="mixed")
    os.umask(0o077)
    args = parser.parse_args()
    asyncio.run(run(args.folder, args.rounds, args.suite))
