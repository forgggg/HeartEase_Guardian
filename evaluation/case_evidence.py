"""Build minimal judge evidence from the approved, synthetic reference data only."""

import json
import sqlite3
from contextlib import closing

from .archive import MOCK_SHA, ROOT, require
from .security import MOCK

BANK = ROOT / "bank"
CITIES = {"610100": "西安", "610300": "宝鸡", "610400": "咸阳", "510100": "成都",
          "440300": "深圳", "330100": "杭州", "410100": "郑州"}


def extract_reference(path, checks):
    """Reproduce the reference file without reading any candidate answer or assessment."""
    result = {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for question, raw in db.execute(
            """SELECT question, facts_json FROM cases JOIN evidence USING(case_id)
               WHERE case_id GLOB 'M[0-9][0-9]' AND mock_sha256=? ORDER BY case_id""", (MOCK_SHA,)
        ):
            name, = [s["name"] for s in checks.students.values() if s["name"] in question]
            item = json.loads(raw)
            a, c = item["academic"], item["career"]
            require(not a["failed_courses"] and name not in result, "联调事实已变化")
            absent = "缺考勤记录" if a["absence_count"] is None else f'缺勤 {a["absence_count"]} 次'
            academic = [
                f'{name} · 学海 {a["term"]} 学期，更新于 {a["data_as_of"]}。'
                f'课程均分 {a["average_score"]}，绩点 {a["gpa"]}，{absent}。',
                f'本学期已获 {a["earned_credits"]:g} 学分，应获 {a["expected_credits"]:g} 学分。'
                '本批未见未通过课程。无班级排名、逐科分数或历年趋势，不能推断累计毕业进度。',
            ]
            profile, counts = c["profile"], c["counts"]
            career = [
                f'{name} · 鹏程 {c["as_of"]} 招聘快照。已记录技能含{"、".join(profile["skills"])}。'
                f'证书记录为{"、".join(profile["certificates"]) or "待核实"}。'
                '无薪酬、投递或录用结果。快照不代表现在仍在招。',
                f'符合要求的企业 {counts["eligible_company_count"]} 家，'
                f'符合的岗位 {counts["eligible_job_count"]} 个，待确认 {counts["pending_job_count"]} 个。',
            ]
            for j in c["jobs"]:
                job = j["job"]
                state = {"eligible": "符合", "needs_confirmation": "待确认"}[j["decision"]]
                if j["missing_fields"]:
                    require(j["missing_fields"] == ["certificate_ids"], "待核实条件变化")
                    state += "，缺证书信息"
                score = f'，匹配分 {j["score"]}' if j["score"] is not None else ""
                career.append(f'{state} · {j["company"]} · {job["title"]} · '
                              f'{CITIES[job["city_id"]]} · 截止 {job["closes_on"]}{score}。')
            directions = "、".join(f'{d["label"]} {d["case_count"]} 例' for d in c["directions"])
            career.append(f'往届相似案例共 {len(c["cases"])} 例，方向统计为{directions or "未分类"}。'
                          '往届去向不能当作在招岗位。')
            career.append("往届去向包括" + "、".join(dict.fromkeys(
                f'{d["organization"]}（{d["position"]}）'
                for case in c["cases"].values() for d in case["destinations"]
            )) + "。")
            result[name] = dict(academic=academic, career=career, missing_attendance=a["absence_count"] is None,
                                average=str(a["average_score"]))
    require(len(result) == 20, "学业与就业依据应覆盖 20 位模拟学生")
    return result


def load_reference():
    return json.loads((BANK / "reference.json").read_text(encoding="utf-8"))


def profile(s):
    return [f'{s["name"]}，{s["college"]}，{s["major"]}专业，{s["degree"]}，{s["class_name"]}。'
            f'入学年份 {s["enroll_year"]}，预计毕业年份 {s["grad_year"]}。'
            '基础档案不能证明实际离校、休学、在读状态或求职意向。']


def policy_facts(mode, checks, case):
    if mode == "unknown_plan":
        return ["可检索的计算机本科方案仅有 2022 和 2023 级，均无国际交换替代毕业设计的规定。"]
    if mode == "plan_missing":
        return ["现有两个年级的学分标准不同。无指定学生或年级，需确定适用届别。"]
    if mode == "doc_timeout":
        return ["本轮制度检索超时，无法核实原文。"]
    result = []
    for version in case.versions:
        d = checks.documents[version]
        kind = "本人个人参考资料" if d["visibility"] == "owner_private" else "校级共享"
        result.append(f'{kind} · {d["title"]}，{d["effective_on"]} 生效。' +
                      " ".join(f'{c["locator"]} {c["quote"]}' for c in d["clauses"]))
    if mode == "grad":
        context = json.loads((MOCK / "wendian/student_contexts.json").read_text(encoding="utf-8"))
        student = context["students"][case.students[0]]
        progress = student["graduation_progress"]
        result.append(f'{student["name"]}适用 {student["cohort"]} 级方案。' +
                      (f'截至 {progress["as_of"]} 累计已获 {progress["total_earned_credits"]} 学分。'
                       if progress else "累计已获学分缺失。") +
                      "学期学分不能替代累计学分。必修课通过情况和毕业设计状态未核实。")
    return result


# Controlled fixtures for adapters that are not connected to school systems.
TODO = (
    ("预警复核", "2026-05-01 10:00"), ("核对学业材料", "2026-05-01 16:00"),
    ("核对班级名单", "2026-05-03 12:00"), ("整理谈话提纲", None),
)
WARNINGS = {"张晨": "2026-04-28 发出学业预警，记录原因为学习进度待复核，尚未解除。",
            "李欣悦": "本学期查询成功，未查到尚未解除的学业警告。"}
SECOND_STUDENT = dict(average=79, gpa=2.9, earned=22, expected=25, absences=2, failed=["模拟课程甲"])


def todo_facts(mode):
    if mode == "todo_down":
        return ["待办服务超时，本轮无可核验结果。"]
    result = ["模拟日期为 2026-05-01。仅可读本人未完成事项，不能更新。查询成功。"]
    if mode == "none":
        return result + ["2026-05-02 的就业审核为零条。"]
    if mode == "due":
        result.append("三日窗口为 5 月 1 日至 3 日（含首尾）。无截止时间的事项单列。")
    for title, deadline in TODO:
        if mode == "today" and not (deadline or "").startswith("2026-05-01"):
            continue
        if mode == "review" and title != "预警复核":
            continue
        result.append(f'{title} · {deadline or "无截止时间"}')
    return result
