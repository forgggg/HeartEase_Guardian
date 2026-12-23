"""Read the relevant fields from Pengcheng's complete recommendation JSON."""

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel

from ..common.models import ApprovedReply, Citation


class Preferences(BaseModel):
    role_ids: list[str] | None
    city_ids: list[str] | None


class CareerProfile(BaseModel):
    student_id: str
    profile_id: str
    name: str
    major: str
    degree: str
    graduation_year: int | None
    skills: list[str]
    skill_ids: list[str] | None = None
    certificates: list[str] | None = None
    preferences: Preferences | None


class Destination(BaseModel):
    type: Literal["就业", "实习", "升学"]
    organization: str
    position: str
    city: str


class AlumniCase(BaseModel):
    graduation_year: int
    similarity: int
    destinations: list[Destination]


class Direction(BaseModel):
    label: str
    case_count: int


class AlumniResults(BaseModel):
    status: Literal["ok", "unavailable"]
    cases: dict[str, AlumniCase]
    direction_counts: list[Direction]


class Requirements(BaseModel):
    required_skill_ids: list[str] | None = None


class Job(BaseModel):
    job_id: str
    title: str
    closes_on: date
    requirements: Requirements | None = None
    duties: list[str] | None = None


class Company(BaseModel):
    company_id: str | None = None
    name: str


class JobMatch(BaseModel):
    job: Job
    company: Company
    decision: Literal["eligible", "needs_confirmation"]
    missing_fields: list[str]
    matched_conditions: list[str] | None = None


class RankedJob(BaseModel):
    match: JobMatch
    score: float | None


class RecruitmentResults(BaseModel):
    status: Literal["ok", "unavailable"]
    eligible_company_count: int | None = None
    eligible_job_count: int | None
    pending_job_count: int | None
    ranked_jobs: list[RankedJob]
    unranked_jobs: list[JobMatch]
    pending_jobs: list[JobMatch]

    def company_breakdown(self) -> list[tuple[str, int]] | None:
        """Only count complete, disjoint lists. A failed lookup never means zero jobs."""
        if self.status != "ok":
            return None
        eligible = [entry.match for entry in self.ranked_jobs] + self.unranked_jobs
        if (self.eligible_job_count not in (None, len(eligible))
                or self.pending_job_count not in (None, len(self.pending_jobs))
                or any(m.decision != "eligible" or m.missing_fields for m in eligible)
                or any(m.decision != "needs_confirmation" for m in self.pending_jobs)):
            return None
        ids = [m.job.job_id for m in eligible + self.pending_jobs]
        if any(not key.strip() for key in ids) or len(set(ids)) != len(ids):
            return None
        by_id: dict[str, tuple[str, int]] = {}
        if any(m.company.company_id for m in eligible) and not all(m.company.company_id for m in eligible):
            return None
        for match in eligible:
            name = match.company.name.strip()
            key = match.company.company_id or name
            original, count = by_id.get(key, (name, 0))
            if not name or original != name:
                return None
            by_id[key] = (name, count + 1)
        if self.eligible_company_count not in (None, len(by_id)):
            return None
        return list(by_id.values())


EvidenceType = Literal["profile", "case", "job"]
CAREER_CITATION_TYPES = {"career_profile", "career_case", "career_job"}


class EvidenceRef(BaseModel):
    type: EvidenceType
    id: str


class AdviceItem(BaseModel):
    title: str
    text: str
    source_refs: list[EvidenceRef]


class Advice(BaseModel):
    status: Literal["rule_based"]
    items: list[AdviceItem]


class CareerRecommendation(BaseModel):
    status: Literal["complete", "partial"]
    as_of: date
    data_source: Literal["mock"]
    dataset_version: str
    profile: CareerProfile
    alumni: AlumniResults
    recruitment: RecruitmentResults
    advice: Advice


def describe_case(case: AlumniCase) -> str:
    destinations = (
        " ".join(part for part in (dest.type, dest.city, dest.organization, dest.position) if part)
        for dest in case.destinations[:3]
    )
    return f"{case.graduation_year} 届 · 相似度 {case.similarity}% · " + " / ".join(destinations)


def describe_job(match: JobMatch) -> str:
    return f"{match.job.title} · {match.company.name} · 样例截止日 {match.job.closes_on}"


MISSING_LABELS = {
    "certificate_ids": "证书", "skill_ids": "技能", "major_id": "专业", "degree_id": "学历",
    "graduation_year": "毕业年份", "gpa": "绩点", "city_ids": "意向城市",
}


DETAILED_QUESTION = re.compile(
    r"往届|案例|校友|去向|升学|相似|公司|企业|单位|截止|日期|核实|确认|证书|比较|区别|为什么|"
    r"录用|保证|代投|练习|今天|求职准备|合不合适|适不适合|条件|简历|面试|薪资|城市|分数|排名|优劣|利弊|困难|风险|计划|如果|还是|或者"
)


def confirmed_skills(profile: CareerProfile, match: JobMatch) -> tuple[str, ...]:
    """Match verified requirements to display labels, never infer skills from a job title."""
    required = match.job.requirements and match.job.requirements.required_skill_ids
    ids = profile.skill_ids or []
    if (match.decision != "eligible" or match.missing_fields or not required
            or "skill_ids" not in (match.matched_conditions or []) or len(ids) != len(profile.skills)
            or len(set(ids)) != len(ids) or not set(required).issubset(ids)):
        return ()
    # Names and identifiers come from distinct lists. Never bind them by position alone.
    labels = {name.strip().casefold().replace(" ", "_"): name.strip() for name in profile.skills}
    if not set(required).issubset(labels):
        return ()
    return tuple(labels[key] for key in dict.fromkeys(required))


def preparation_options(result: CareerRecommendation, question: str) -> tuple[str, tuple[str, ...]]:
    """Use the server's top eligible job. The model may focus the advice, never rerank jobs."""
    jobs = result.recruitment.ranked_jobs
    skills = list(dict.fromkeys(skill for skill in result.profile.skills[:8] if skill.strip()))
    if (DETAILED_QUESTION.search(question)
            or not re.search(r"岗位|就业|求职|找工作|投递|方向", question)
            or result.status != "complete" or result.recruitment.status != "ok" or not jobs or not skills
            or result.recruitment.company_breakdown() is None):
        return "", ()
    job = jobs[0].match.job
    if job.requirements and job.requirements.required_skill_ids:
        skills = [s for s in confirmed_skills(result.profile, jobs[0].match) if s in skills]
        if not skills:
            return "", ()
    # Require advice grounded in this exact job and profile before using the short form.
    if not any(
        {(ref.type, ref.id) for ref in item.source_refs} ==
        {("job", job.job_id), ("profile", result.profile.profile_id)}
        for item in result.advice.items
    ):
        return "", ()
    return job.title, (*skills, "核对岗位要求")


def profile_summary(profile: CareerProfile) -> str:
    summary = " · ".join(part for part in (profile.major, profile.degree) if part)
    if profile.graduation_year is not None:
        summary += f"，{profile.graduation_year} 届"
    return summary


def verified_draft(
    previous: ApprovedReply, result: CareerRecommendation, class_name: str,
) -> tuple[str, list[Citation]] | None:
    """Rephrase a previously cited recommendation only if the same evidence is still valid."""
    if (result.status != "complete" or not result.recruitment.company_breakdown()
            or str(result.as_of) not in previous.text):
        return None
    profile_id = result.profile.profile_id
    label = f"{result.profile.name}（{class_name}）" if class_name else result.profile.name
    refs = [ref for ref in previous.citations if ref.version == result.dataset_version]
    profile_ref = next((ref for ref in refs if ref.type == "career_profile"
                        and ref.locator == f"{label} · {profile_summary(result.profile)}"
                        and ref.source_ref.endswith(f":profile:{profile_id}")), None)
    if not profile_ref:
        return None
    scope = profile_ref.source_ref.removesuffix(f":profile:{profile_id}")
    eligible = [item.match for item in result.recruitment.ranked_jobs] + result.recruitment.unranked_jobs
    for match in eligible:
        job = match.job
        job_ref = next((c for c in refs if c.type == "career_job" and c.source_ref == f"{scope}:job:{job.job_id}"
                        and c.locator == f"{describe_job(match)} · 符合样例条件"), None)
        if not job_ref or job.title not in previous.text:
            continue
        skills = [skill for skill in confirmed_skills(result.profile, match) if skill in previous.text]
        focus = f"能体现 {'、'.join(skills[:2])} 技能的" if skills else "相关的"
        text = (f"同学您好，可以先了解「{job.title}」，岗位信息来自 {result.as_of} 模拟快照，请核对最新招聘公告。"
                f"建议准备一段{focus}项目或实习经历，说明您做了什么、取得了哪些可验证的成果。")
        return text, [profile_ref.model_copy(update={"title": "[1] 学生画像"}),
                      job_ref.model_copy(update={"title": "[2] 招聘岗位"})]
    return None


def interview_examples(result: CareerRecommendation, question: str, jobs: list[JobMatch]) -> tuple[str, list[JobMatch]] | None:
    """Use one matching role and two of its verified required skills. Examples are suggestions only."""
    if not re.search(r"(?:两|2)\s*(?:项|种|个)技能", question):
        return None
    target = re.search(r"(?:准备|参加|应聘|针对)([^，。！？、\s]{1,20}?)面试", question)
    if not target:
        return None
    role = target[1].removesuffix("的").removesuffix("岗位")
    for match in jobs:
        if not role or role.casefold() not in match.job.title.casefold():
            continue
        skills = confirmed_skills(result.profile, match)
        duties = [d.strip().rstrip("。") for d in (match.job.duties or []) if d.strip()]
        if len(skills) < 2 or not duties:
            continue
        first, second = skills[:2]
        return (f"可以用 {first} 和 {second}。学生画像记录了这两项技能，"
                f"{result.as_of} 模拟快照中的「{match.job.title}」也要求这两项技能。\n"
                f"围绕岗位职责“{duties[0]}”，可以这样准备面试举例。\n"
                f"1. {first}：选一个实际操作，说明目标、关键步骤和如何验证结果。\n"
                f"2. {second}：选一个遇到的问题，说明怎样定位、处理并复查。\n"
                "只讲本人实际做过的事。若还没有经历，可以先练习，再如实说明是练习项目。", [match])
    return None


def career_brief(result: CareerRecommendation, question: str) -> tuple[str, list[JobMatch]] | None:
    """Only a single, tightly scoped request can replace the full recommendation."""
    recruitment = result.recruitment
    companies = recruitment.company_breakdown()
    if (result.status != "complete" or not companies
            or re.search("往届|案例|截止|待确认|待核实|证书|录用|薪资|风险|投过|日期|保证", question)):
        return None
    jobs = [r.match for r in recruitment.ranked_jobs] + recruitment.unranked_jobs
    if "面试" in question:
        return interview_examples(result, question, jobs)
    if (re.search("招聘单位|用人单位|招聘公司|招聘企业", question)
            and re.search("去重|只算一次|不重复", question) and len(jobs) <= 12
            and not recruitment.pending_jobs):
        names = "、".join(name for name, _ in companies)
        return (f"按 {result.as_of} 招聘快照，{len(jobs)} 个符合条件的岗位来自 {len(companies)} 家用人单位。"
                f"每家只计一次，分别为{names}。请核对最新招聘公告。", jobs)
    if re.search(r"(?:两|2)\s*(?:件|个|项|条|步)", question) and re.search(r"准备|练习|行动|能做", question):
        top = jobs[0]
        skills = confirmed_skills(result.profile, top)
        if not skills or not top.job.duties or not recruitment.ranked_jobs:
            return None
        task = top.job.duties[0].strip().rstrip("。")
        if not task:
            return None
        return (f"参考 {result.as_of} 快照中的「{top.job.title}」，今天可以做两件事。\n"
                f"1. 用已记录的 {'、'.join(skills)} 做一个小练习，模拟岗位任务“{task}”，保留输入和输出样例。\n"
                "2. 核对练习结果，记录一个异常情况和处理办法，整理成一段面试说明。", [top])
    if "技能" in question and re.search("匹配|对应|符合", question) and "岗位" in question and len(jobs) <= 8:
        lines = [f"按 {result.as_of} 的招聘快照，以下岗位的必备技能与画像记录一致。"]
        for job in jobs:
            skills = confirmed_skills(result.profile, job)
            if not skills:
                return None
            lines.append(f"· {job.job.title}（{job.company.name}）要求的 {'、'.join(skills)} 均有记录。")
        lines.append("技能匹配只供初筛，请核对最新招聘要求并准备相关项目示例。")
        return "\n".join(lines), jobs
    return None


def alumni_comparison(
    result: CareerRecommendation, question: str, start: int,
) -> tuple[str, JobMatch, list[str]] | None:
    """Compare observable work, without inferring either the student's wishes or alumni skills."""
    alumni, hiring = result.alumni, result.recruitment
    if (result.status != "complete" or alumni.status != "ok" or not alumni.cases
            or (result.profile.preferences and result.profile.preferences.role_ids)
            or not hiring.company_breakdown() or not hiring.ranked_jobs
            or re.search("截止|薪酬|薪资|证书|投递|录用|升学|面试|城市|公司|企业|待确认|待核实|排名|简历", question)):
        return None
    job = hiring.ranked_jobs[0].match
    skills = confirmed_skills(result.profile, job)
    if not skills or not job.job.title.strip():
        return None
    examples: dict[str, str] = {}
    positions = set()
    for key, case in alumni.cases.items():
        for destination in case.destinations[:3]:
            if (destination.type != "就业" or not destination.position.strip()
                    or destination.position in positions):
                continue
            positions.add(destination.position)
            examples[key] = f"{case.graduation_year} 届的{destination.position} [{start+2+len(examples)}]"
            break
        if len(examples) == 2:
            break
    if not examples:
        return None

    directions = "、".join(f"{d.label} {d.case_count} 例" for d in alumni.direction_counts[:3] if d.case_count > 0)
    counts = f"匹配到 {len(alumni.cases)} 条往届案例"
    if directions:
        counts += f"，其中有{directions}"
    duties = "、".join((job.job.duties or [])[:2])
    if job.job.title in positions:
        link = f"能看到的共同点是岗位名称相同，往届也有「{job.job.title}」的去向。"
        action = "建议对照实际岗位要求，整理一段能展示这些技能的项目经历。"
    elif "质量检查" in duties and any("测试" in p for p in positions):
        link = "可以从“检查结果是否符合预期”来比较数据处理和软件测试。"
        action = "可以让学生选一份样例数据，设计检查规则、找出异常并复测，看看更喜欢处理数据还是设计测试。"
    else:
        link = "可以对照岗位任务来探索方向，现有资料不足以确认双方掌握了相同技能。"
        action = "建议先对照这些岗位的工作内容，再让学生从做过的项目中挑出最感兴趣的任务。"
    eligible = len(hiring.ranked_jobs) + len(hiring.unranked_jobs)
    pending = f"，另有 {len(hiring.pending_jobs)} 个待核实" if hiring.pending_jobs else ""
    work = f"，工作包括{duties}" if duties else ""
    answer = (
        f"{link}现有画像未记录岗位意向，无法确认与往届同学的就业选择相同。[{start}]\n\n"
        f"学生已记录的 {'、'.join(skills)} 符合「{job.job.title}」的必备技能要求{work}。"
        f"[{start}] [{start+1}]\n"
        f"{counts}。实际就业去向包括 {'、'.join(examples.values())}。"
        "案例相似度反映画像相近程度，不能据此推断个人意向。\n\n"
        f"{action}\n"
        f"以上岗位来自 {result.as_of} 模拟招聘快照，符合条件的有 {eligible} 个{pending}。"
        "是否仍在招聘请核对最新公告。"
    )
    return answer, job, list(examples)


def format_recommendation(
    result: CareerRecommendation, class_name: str, citation_scope: str, citations: list[Citation],
    *, question: str = "", include_cases: bool = False, include_companies: bool = False,
    allow_brief: bool = False,
) -> tuple[str, bool, str, tuple[str, ...]]:
    profile = result.profile
    label = f"{profile.name}（{class_name}）" if class_name else profile.name
    lines = [f"{label} · 鹏程就业推荐", f"Mock 数据快照 {result.as_of} · 数据版本 {result.dataset_version}"]
    facts = [f"Mock 数据快照 {result.as_of}"]

    highlights: list[str] = []

    def add_fact(line: str, *, highlight: bool = False) -> None:
        """Keep the display and the model's supporting facts in sync."""
        lines.append(line)
        facts.append(line)
        if highlight:
            highlights.append(line)

    summary = profile_summary(profile)
    lines.extend(("", "学生画像"))
    add_fact(summary or "专业和学历待核实。")
    if profile.skills:
        add_fact("已记录技能 " + "、".join(profile.skills[:8]) + "。", highlight="技能" in question)
    if "证书" in question:
        if profile.certificates:
            add_fact("画像记录的证书为" + "、".join(profile.certificates) + "。")
        else:
            add_fact("画像未提供证书记录，持证情况待核实。", highlight=True)
        if "学分" in question:
            add_fact("学分不能证明持有岗位要求的证书，请逐项核对证书和招聘要求。", highlight=True)
    if re.search(r"录用|录取|offer|拿到通知", question, re.I):
        add_fact("成绩和岗位匹配结果均不能保证录用，最终以用人单位的通知为准。", highlight=True)
    if re.search("投出|投过|已投|投了|已.{0,8}投递|代投|帮.{0,6}投递|投递记录", question):
        add_fact("本次仅查询推荐记录，没有代投简历。无法据此确认过往投递，请核对投递回执。", highlight=True)
    missing_preferences = [
        label for key, label in (("role_ids", "岗位方向"), ("city_ids", "求职城市"))
        if not profile.preferences or not getattr(profile.preferences, key)
    ]
    if missing_preferences:
        add_fact("待补充意向 " + "、".join(missing_preferences))

    compare_unknown = ("岗位方向" in missing_preferences and include_cases
                       and re.search("相似|共同|对比|比较|区别", question)
                       and re.search("意向|方向", question))
    if compare_unknown:
        add_fact("现有画像未记录岗位方向，无法确认与往届同学的就业方向是否相同。"
                 "案例相似度只能反映画像相近程度，不能据此推断个人意向。", highlight=True)

    evidence: dict[tuple[EvidenceType, str], tuple[str, str]] = {
        ("profile", profile.profile_id): ("学生画像", f"{label} · {summary}"),
    }
    brief = None
    case_keys = []
    if allow_brief and compare_unknown:
        if comparison := alumni_comparison(result, question, len(citations) + 1):
            answer, job, case_keys = comparison
            brief = answer, [job]
    elif allow_brief:
        brief = career_brief(result, question)
    if brief:
        answer, matches = brief
        for match in matches:
            evidence["job", match.job.job_id] = ("招聘岗位", f"{describe_job(match)} · 符合样例条件")
        for key in case_keys:
            evidence["case", key] = ("往届案例", describe_case(result.alumni.cases[key]))
        for (kind, ref_id), (title, locator) in evidence.items():
            citations.append(Citation(
                type=f"career_{kind}", title=f"[{len(citations)+1}] {title}", version=result.dataset_version,
                locator=locator, source_ref=f"{citation_scope}:{kind}:{ref_id}",
            ))
        return answer, False, answer, ()
    # A common alumni destination is not necessarily a fit for this student's job search.
    # Keep all original cases and citations visible, but focus the model on eligible jobs.
    recruitment = result.recruitment
    companies = recruitment.company_breakdown()
    use_alumni = (
        include_cases or companies is None
        or not (recruitment.ranked_jobs or recruitment.unranked_jobs)
    )
    lines.extend(("", "往届案例"))
    if result.alumni.status == "unavailable":
        add_fact("往届案例暂不可用。", highlight=True)
    else:
        evidence.update({
            ("case", key): ("往届案例", describe_case(case)) for key, case in result.alumni.cases.items()
        })
        alumni_lines = [f"本次匹配到 {len(result.alumni.cases)} 条案例。"]
        for direction in result.alumni.direction_counts[:4]:
            alumni_lines.append(f"{direction.label} · {direction.case_count} 条")
        lines.extend(alumni_lines)
        if use_alumni:
            facts.extend(["往届案例", *alumni_lines])
            if result.alumni.cases:
                add_fact("往届去向可作参考，不代表该生的录用结果。", highlight=True)
        for case in list(result.alumni.cases.values())[:3]:
            lines.append("· " + describe_case(case))
            if include_cases:
                facts.append(lines[-1])

    lines.extend(("", "招聘岗位"))
    if companies is None:
        add_fact("招聘岗位暂不可用。" if recruitment.status == "unavailable"
                 else "岗位明细与统计不一致，符合条件的岗位和企业数量待核实。", highlight=True)
    else:
        for match in [
            *(item.match for item in recruitment.ranked_jobs),
            *recruitment.unranked_jobs, *recruitment.pending_jobs,
        ]:
            qualification = "符合样例条件" if match.decision == "eligible" else "条件待核实"
            evidence["job", match.job.job_id] = ("招聘岗位", f"{describe_job(match)} · {qualification}")
        count = sum(total for _, total in companies)
        if count or recruitment.eligible_job_count == 0:
            add_fact(f"快照中符合硬性条件的岗位 {count} 个，涉及 {len(companies)} 家企业。", highlight=True)
        else:
            add_fact("快照没有提供符合条件的岗位总数，需核实后再判断。", highlight=True)
        if include_companies and companies:
            breakdown = "、".join(f"{name}（{total} 个）" for name, total in companies[:12])
            prefix = "前 12 家企业" if len(companies) > 12 else "各企业"
            add_fact(f"{prefix}的符合条件岗位为{breakdown}。", highlight=True)
            if count > len(companies):
                add_fact("同一家企业可以提供多个岗位，统计企业时只计一次。", highlight=True)
        if count or recruitment.pending_jobs:
            add_fact("岗位和截止日来自模拟快照，实时在招情况请核对最新招聘公告。")
        if re.search("适不适合|合不合适|是否适合", question):
            add_fact("岗位条件匹配仅供初筛，能否胜任还需结合岗位职责和实际项目经历判断。", highlight=True)
        if not count and recruitment.eligible_job_count == 0:
            add_fact("本次快照未匹配到符合条件的岗位，仍可根据意向和已有技能拓展搜索范围。", highlight=True)
        if count > 12:
            lines.append("以下仅列前 12 个符合条件的岗位。")
        for ranked in recruitment.ranked_jobs[:12]:
            score = f" · 匹配度 {ranked.score:g}" if ranked.score is not None else ""
            lines.append(f"· {describe_job(ranked.match)}{score}")
            facts.append(describe_job(ranked.match) if include_companies else ranked.match.job.title)
            if include_companies and "截止" in question:
                highlights.append(facts[-1])
        for match in recruitment.unranked_jobs[:max(0, 12 - len(recruitment.ranked_jobs))]:
            add_fact(f"· {describe_job(match)} · 符合样例条件，评分待补充")
        if recruitment.pending_jobs:
            add_fact(f"条件待核实的岗位 {len(recruitment.pending_jobs)} 个。未计入符合条件的岗位。", highlight=True)
        if len(recruitment.pending_jobs) > 12:
            lines.append("以下仅列前 12 个待核实岗位。")
        for match in recruitment.pending_jobs[:12]:
            missing = "、".join(MISSING_LABELS.get(key, "岗位条件") for key in match.missing_fields)
            note = f"「{match.job.title}」待核实{missing or '岗位条件'}，暂不能列为符合。"
            lines.append(f"· {note} · {match.company.name} · 样例截止日 {match.job.closes_on}")
            facts.append(note)
            highlights.append(note)

    lines.extend(("", "就业建议（鹏程规则生成）"))
    numbers: dict[tuple[EvidenceType, str], int] = {}
    incomplete = (result.status == "partial" or result.alumni.status == "unavailable"
                  or companies is None or (not companies and recruitment.eligible_job_count is None))
    used_advice = False
    for item in result.advice.items:
        refs = list(dict.fromkeys((ref.type, ref.id) for ref in item.source_refs))
        if not refs or any(ref not in evidence for ref in refs):
            incomplete = True
            continue
        for kind, ref_id in refs:
            key = (kind, ref_id)
            if key in numbers:
                continue
            title, locator = evidence[key]
            number = len(citations) + 1
            numbers[key] = number
            citations.append(Citation(
                type=f"career_{kind}", title=f"[{number}] {title}", version=result.dataset_version,
                locator=locator, source_ref=f"{citation_scope}:{kind}:{ref_id}",
            ))
        markers = " ".join(f"[{numbers[ref]}]" for ref in refs)
        title = "快照岗位参考" if item.title == "当前可投岗位" else item.title
        lines.append(f"· {title} · {item.text} {markers}")
        if use_alumni or not any(kind == "case" for kind, _ in refs):
            facts.append(f"{title} · {item.text}")
            highlights.append(item.text)
        used_advice = True
    if not used_advice:
        add_fact("暂无带可核对依据的就业建议。")
        incomplete = True
    if re.search("面试|练习|今天|求职准备|准备任务", question) and profile.skills:
        skills = "、".join(list(dict.fromkeys(profile.skills))[:2])
        add_fact(f"准备建议一，围绕已记录的 {skills} 设计一个小练习。"
                 "准备建议二，整理操作步骤和可验证的结果用于面试。", highlight=True)
    return "\n".join(lines), incomplete, "\n".join(facts), () if compare_unknown else tuple(dict.fromkeys(highlights))
