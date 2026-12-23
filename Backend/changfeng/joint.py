"""Compose a scoped academic + career answer from one verified student's evidence."""
import re
from dataclasses import dataclass

from ..intent.models import IntentTask
from .academic import ATTENDANCE, academic_facts, attendance_unavailable, unavailable_period
from .career import (
    MISSING_LABELS, CareerRecommendation, JobMatch, confirmed_skills, describe_case, describe_job,
)
from .harness import AcademicOverview
from ..common.models import Citation
from .reply_model import Evidence


# Keep comparisons, other periods and requests for detailed source records on the full path.
DETAIL = re.compile(
    r"详细|完整|所有|全部|明细|原始|展开|分别列出|排名|名次|趋势|毕业|各科|单科|成绩单|"
    r"薪资|工资|城市|待遇|简历|计划|面试|投过|投递记录|代投|截止|理由|对比|风险|录取|实习岗位|"
    r"挂科原因|专业限制|实习经历|意向|有哪些企业|哪些公司|几家|几[个种]|对照"
)
DRAFT = re.compile(r"短信|草稿|可转发|(?:发给|转给|直接发)(?:他|她|同学|学生|本人)")
CASES = re.compile("往届|校友|就业案例|相似案例")
ASSURANCE = re.compile(r"录用|拿到offer|拿到通知|保证.{0,5}就业", re.I)
PENDING = re.compile("待核实|待确认|还不能|不符合|没达标|哪些条件")
MULTIPLE = re.compile("哪些|方向|选择|几个|多[种个]|岗位列表")
TALK = re.compile("谈话|面谈|提纲|清单")


@dataclass(frozen=True)
class JointAnswer:
    """All displayed text except the optional choice is fixed before the model call."""

    body: str
    citations: list[Citation]
    action: Evidence | None = None
    suffix: str = ""

    def render(self, selected: str | None = None) -> str:
        if not self.action:
            return self.body + self.suffix
        options = self.action.choices
        choice = selected if selected in options else options[0]
        return f"{self.body}\n{choice}{self.suffix}"


def wants_draft(question: str) -> bool:
    return bool(DRAFT.search(re.sub(r"(?:不要|不用|别|不必)(?:直接)?(?:转发给|发给|转给|转发)", "", question)))


def academic_section(data: AcademicOverview, task: IntentTask, question: str) -> str:
    details, _, focus = academic_facts(data, task, question)
    # Keep broad academic overviews, but isolate a single requested metric such as GPA.
    if re.search("学业|学习情况|课程修读", question) and not re.search("学业成绩", question):
        focus = tuple(details)
    facts = [s.removeprefix("样例").removeprefix("记录中").replace("对应应获学分", "应获学分")
             for s in focus if not s.startswith("资料日期 ")]
    if attendance_unavailable(data) and not any("考勤数据未提供" in x for x in facts):
        facts.append("考勤数据未提供。")
    if not facts:
        return ""
    updated = f"，更新于 {data.data_as_of[:10]}" if data.data_as_of else "，更新日期待核实"
    return f"学业记录（学海 · {data.term} 学期{updated}）\n" + "".join(facts)


def cited_job(result: CareerRecommendation, match: JobMatch, profile_ref: Citation, index: int) -> Citation:
    # Derive locators only from rows validated in the same recommendation snapshot.
    scope = profile_ref.source_ref.removesuffix(f":profile:{result.profile.profile_id}")
    state = "符合样例条件" if match.decision == "eligible" else "条件待核实"
    return Citation(type="career_job", title=f"[{index}] 招聘岗位", version=result.dataset_version,
                    locator=f"{describe_job(match)} · {state}", source_ref=f"{scope}:job:{match.job.job_id}")


def alumni_section(result: CareerRecommendation, profile_ref: Citation, citations: list[Citation],
                   refs: list[Citation]) -> str | None:
    """Start with a cited case, then contrast another verified outcome from this snapshot."""
    scope = profile_ref.source_ref.removesuffix(f":profile:{result.profile.profile_id}")
    if result.alumni.status != "ok":
        return None
    lines = []
    for key, case in result.alumni.cases.items():
        ref = next((c for c in citations if c.type == "career_case" and c.version == result.dataset_version
                    and c.source_ref == f"{scope}:case:{key}" and c.locator == describe_case(case)), None)
        if not ref or not any(d.type == "就业" for d in case.destinations[:3]):
            continue
        refs.append(ref.model_copy(update={"title": f"[{len(refs)+1}] 往届案例"}))
        lines.append(f"{ref.locator} [{len(refs)}]。")
        if len(lines) == 2:
            break
    if not lines:
        return None
    if len(lines) == 1:
        for key, case in result.alumni.cases.items():
            locator = describe_case(case)
            if (not any(d.type == "就业" for d in case.destinations[:3])
                    or any(ref.locator == locator for ref in refs)):
                continue
            refs.append(Citation(type="career_case", title=f"[{len(refs)+1}] 往届案例",
                                 version=result.dataset_version, locator=locator, source_ref=f"{scope}:case:{key}"))
            lines.append(f"{locator} [{len(refs)}]。")
            break
    return "\n".join(lines + ["可对照岗位职责，梳理自己做过的项目和承担的工作。往届去向仅供参考。"])


def action_evidence(result: CareerRecommendation) -> Evidence | None:
    """Only the preparation action is selectable. Keep all facts and caveats outside the model."""
    if not result.recruitment.ranked_jobs:
        return None
    top = result.recruitment.ranked_jobs[0].match
    skills = confirmed_skills(result.profile, top)
    if not skills:
        return None
    duty = next((s.strip() for s in top.job.duties or [] if s.strip() and len(s) <= 60), "")
    example = f"围绕「{duty}」" if duty else f"围绕 {skills[0]} 技能"
    choices = (
        f"建议{example}准备一个项目或练习案例，说明自己的任务、做法和结果。",
        f"面谈时可以问学生，在哪次练习中用过 {skills[0]}，遇到了什么问题，又是怎么验证结果的。",
        f"建议{example}完成一次小练习，保留操作步骤和结果，展示自己运用 {skills[0]} 的能力。",
    )
    record = f"模拟岗位「{top.job.title}」要求的已核实技能有{'、'.join(skills[:2])}。"
    return Evidence("action", "鹏程", "\n".join((record, *choices)), choices, single_action=True)


def job_section(result: CareerRecommendation, question: str, profile_ref: Citation,
                refs: list[Citation]) -> str | None:
    recruitment = result.recruitment
    ranked = [item.match for item in recruitment.ranked_jobs]
    eligible = ranked + recruitment.unranked_jobs
    pending = recruitment.pending_jobs
    if not eligible and recruitment.eligible_job_count != 0:
        return None
    if PENDING.search(question) and not pending and recruitment.pending_job_count != 0:
        return None
    if len(pending) > 3 or (MULTIPLE.search(question) and len(eligible) > 6):
        return None

    lines = []
    if not eligible:
        lines.append("这批模拟岗位中，没有已确认符合全部硬性条件的岗位。")
        skills = "、".join(s.strip() for s in result.profile.skills[:2] if s.strip())
        if skills:
            lines.append(f"可从画像已记录的 {skills} 入手 [1]，按技能检索新岗位，再逐项核对招聘要求。")
        else:
            lines.append("可放宽岗位方向后再筛选。")
    else:
        top = eligible[0]
        skills = confirmed_skills(result.profile, top)
        if not ranked or not skills:
            return None
        # A recommendation requires a profile + job link from Pengcheng, not just a job title.
        if not any({(r.type, r.id) for r in item.source_refs} ==
                   {("profile", result.profile.profile_id), ("job", top.job.job_id)}
                   for item in result.advice.items):
            return None
        display = eligible if MULTIPLE.search(question) and not PENDING.search(question) else [top]
        count = f"快照中有 {len(eligible)} 个岗位符合硬性条件。"
        if re.search("数据有关|数据相关|数据类|数据岗", question):
            display = [m for m in eligible if "数据" in m.job.title]
            if not display or top not in display:
                return None
            count = f"按岗位名称筛选，有 {len(display)} 个符合硬性条件的数据相关岗位。"
        refs.append(cited_job(result, top, profile_ref, len(refs) + 1))
        skill_text = "、".join(skills[:2])
        lines.append(f"{count}可先了解{top.company.name}的「{top.job.title}」"
                     f"，画像中记录的 {skill_text} 与该岗技能要求相符 [1][{len(refs)}]。")
        others = []
        for match in display[1:]:
            refs.append(cited_job(result, match, profile_ref, len(refs) + 1))
            others.append(f"{match.job.title} [{len(refs)}]")
        if others:
            lines.append("其他可参考的岗位有" + "、".join(others) + "。")
        if "行业" in question:
            lines.append("目前缺少行业适配依据，可结合学生意愿和岗位职责进一步比较。")
    checks = []
    for match in pending:
        refs.append(cited_job(result, match, profile_ref, len(refs) + 1))
        missing = "、".join(dict.fromkeys(MISSING_LABELS.get(k, "岗位条件") for k in match.missing_fields))
        checks.append(f"「{match.job.title}」待核实{missing or '岗位条件'}，未计入符合条件的岗位 [{len(refs)}]。")
    if PENDING.search(question):
        lines = (checks or ["这批记录中没有待确认岗位。"]) + lines
    else:
        lines.extend(checks)
    lines.append("当前是否在招，请核对最新招聘公告。")
    return "\n".join(lines)


def compose_joint(question: str, task: IntentTask, academic: AcademicOverview, result: CareerRecommendation,
                  citations: list[Citation], profile_ref: Citation, *, career_first: bool) -> JointAnswer | None:
    """A compact answer is optional. Never suppress a missing or inconsistent dependency."""
    if (task.intent != "academic_review" or academic.student_id != result.profile.student_id
            or unavailable_period(academic, task, question) or result.status != "complete"
            or result.recruitment.company_breakdown() is None or result.alumni.status != "ok"
            or profile_ref.type != "career_profile" or profile_ref.version != result.dataset_version
            or not profile_ref.source_ref.endswith(f":profile:{result.profile.profile_id}")
            or DETAIL.search(question) or wants_draft(question) or "事实" in question
            or ("证书" in question and not re.search("待核实|待确认|还不能", question))
            or set(academic.missing_fields) - {"attendance"}):
        return None
    school = academic_section(academic, task, question)
    if not school:
        return None
    refs = [profile_ref.model_copy(update={"title": "[1] 学生画像"})]
    if CASES.search(question):
        if re.search("招聘|岗位推荐|推荐岗位|同时.{0,4}岗位", question):
            return None
        career = alumni_section(result, profile_ref, citations, refs)
        label = "往届案例"
        if career:
            career = "按该生画像 [1] 匹配的往届去向示例\n" + career
    else:
        career = job_section(result, question, profile_ref, refs)
        label = "就业建议"
    if not career:
        return None
    if ASSURANCE.search(question):
        career = "不能保证录用。学业成绩和岗位匹配结果都不能替代用人单位的录用决定。\n" + career
    if attendance_unavailable(academic) and ATTENDANCE.search(question) and label == "就业建议":
        career = "缺少考勤记录，仍可按就业画像查询岗位。\n" + career
    career = f"{label}（鹏程 · {result.as_of} 模拟快照）\n{career}"
    action = None
    if label == "就业建议" and not PENDING.search(question):
        action = action_evidence(result)
    tail = ""
    if TALK.search(question):
        school = ("2. " if career_first else "1. ") + school
        career = ("1. " if career_first else "2. ") + career
        tail = "\n\n3. 和学生确认最感兴趣的方向，约定下一次核对项目材料的时间。"
    if career_first:
        return JointAnswer(career, refs, action, f"\n\n{school}{tail}")
    return JointAnswer(f"{school}\n\n{career}", refs, action, tail)
