"""Re-read each permitted domain. Nothing in a transcript is evidence for a current claim."""
from dataclasses import dataclass
from datetime import date

from ..common.models import Citation, TurnContext
from ..common.session_memory import AnalysisRead
from .academic import attendance_unavailable, single_metric, unavailable_period
from .career import CareerRecommendation, confirmed_skills, describe_job
from .fenghuo import run_fenghuo
from .harness import AcademicOverview, Harness, fenghuo_purpose
from .intent_preview import PLAN_CREDITS, demo_student_result, resolve_demo_students
from .memory import canonical
from .session_context import TOPIC, has_unresolved


@dataclass(frozen=True)
class Finding:
    domain: str
    source: str
    detail: str = ""
    action: str = ""
    prompt: str = ""
    gap: str = ""
    refs: tuple[str, ...] = ()
    citations: tuple[Citation, ...] = ()
    as_of: str = ""
    unavailable: bool = False
    # Only a non-identifying, server-written focus may be selected by the reply model.
    focus: str = ""
    version: str = ""
    version_changed: bool = False

    @property
    def stamp(self) -> str:
        if not self.version:
            return self.as_of
        changed = "，版本已更新" if self.version_changed else ""
        return f"{self.as_of}，版本 {self.version}{changed}"


def _missing(read: AnalysisRead, *, unavailable: bool = False, reason: str = "") -> Finding:
    topic = TOPIC[read.task.intent]
    reason = reason or ("服务暂不可用，请稍后重查。" if unavailable else "缺少可核验记录，请核对查询范围。")
    return Finding(read.task.intent, topic, gap=topic + reason, unavailable=unavailable)


def _valid_date(current: str, prior: str | None) -> bool:
    try:
        stamp = date.fromisoformat(current[:10])
    except ValueError:
        return False
    if prior:
        try:
            return stamp >= date.fromisoformat(prior[:10])
        except ValueError:
            # Some older versions had a dataset label instead of a date.
            pass
    return True


def _academic(read: AnalysisRead, data: AcademicOverview, ref: str) -> Finding:
    task = read.task
    if period := unavailable_period(data, task, ""):
        return _missing(read, reason=f"缺少与{period}匹配的学期记录，请核对成绩单。")
    if not _valid_date(data.data_as_of, read.prior_date):
        return _missing(read, reason="资料日期缺失或早于上次记录，需核对同步批次。")
    action = "请学生选出一门投入最多的课，带上近期作业，一起确定下周的复习安排。"
    prompt = "最近哪门课最费力？能否一起看一次作业，找出最先卡住的环节？"
    focus = "先核对近期课程进度，确定一项学习支持。"
    gap = ""
    if task.metric:
        metric = single_metric(data, task, "", task.metric)
        if not metric or metric[1]:
            return _missing(read, reason=f"尚缺{task.metric}记录，请核对{data.term}学期数据。")
        detail = metric[0]
        if task.metric == "缺勤次数":
            action = "按课程核对考勤和请假记录，约定下次核对时间。"
            prompt = "这学期的出勤记录是否准确？有哪些排课或到课困难？"
    else:
        parts = []
        if data.average_score is not None:
            parts.append(f"平均分 {data.average_score:g}")
        if data.earned_credits is not None:
            parts.append(f"已获学分 {data.earned_credits:g}")
        if not attendance_unavailable(data):
            parts.append(f"缺勤 {data.absence_count} 次")
        if data.failed_courses:
            course = data.failed_courses[0]
            parts.append("未通过课程包括" + "、".join(data.failed_courses[:3]))
            action = f"先核对《{course}》的补考或重修安排，再与学生确定每周复习时段。"
            prompt = f"学习《{course}》时，哪一部分最需要帮助？"
            focus = "先逐门核对未通过课程的补修窗口。"
        if not parts:
            return _missing(read)
        detail = f"{data.term} 学期，" + "，".join(parts) + "。"
        if data.missing_fields or data.failed_courses is None:
            gap = "学业记录有缺项，需向教务核对完整成绩单。"
    return Finding(task.intent, "学海", detail, action, prompt, gap, (ref,), as_of=data.data_as_of, focus=focus)


def _career(read: AnalysisRead, data: CareerRecommendation, ref: str, request_id: str) -> Finding:
    stamp = data.as_of.isoformat()
    if not _valid_date(stamp, read.prior_date):
        return _missing(read, reason="本次快照早于此前记录，请核对岗位资料的更新日期。")
    recruitment = data.recruitment
    if recruitment.status != "ok":
        return _missing(read, unavailable=True)
    jobs = [j.match for j in recruitment.ranked_jobs] + recruitment.unranked_jobs
    job = next((j for j in jobs if j.decision == "eligible" and not j.missing_fields
                and j.job.closes_on >= data.as_of), None)
    if not job:
        reason = ("有岗位条件尚待确认，请核实岗位要求及证明材料。" if recruitment.pending_jobs
                  else "暂无可核验的匹配岗位，请与学生确认意向方向并更新岗位清单。")
        return _missing(read, reason=reason)
    title = job.job.title
    skills = confirmed_skills(data.profile, job)
    preparation = f"能体现{skills[0]}的" if skills else "与岗位要求对应的"
    detail = (f"模拟快照中有匹配岗位「{title}」，样例截止日 {job.job.closes_on}。"
              "岗位是否仍开放以及学生本人意愿需另行确认。")
    gaps = []
    if data.status == "partial":
        gaps.append("就业资料不完整，需核实岗位条件。")
    if recruitment.pending_jobs:
        gaps.append("另有岗位条件待核实，暂不作为匹配结论。")
    citation = Citation(type="career_job", title="鹏程 · 岗位快照", version=data.dataset_version,
                        locator=describe_job(job), source_ref=f"career:{request_id}:{read.task.id}:job:{job.job.job_id}")
    return Finding(
        read.task.intent, "鹏程", detail, f"先询问是否考虑「{title}」，再准备一段{preparation}项目经历。",
        f"「{title}」的哪些工作内容符合您的兴趣？您愿意用哪个项目展示自己的能力？",
        "".join(gaps), (ref,), (citation,), as_of=stamp, version=data.dataset_version,
        version_changed=bool(read.prior_version and read.prior_version != data.dataset_version),
        focus="先核对求职意愿、岗位条件和申请时间。",
    )


def _risk(read: AnalysisRead, detail: str, refs: tuple[str, ...], citations: tuple[Citation, ...],
          incomplete: bool, stamp: str = "") -> Finding:
    task = read.task
    if (stamp or read.prior_date) and not _valid_date(stamp, read.prior_date):
        return _missing(read, reason="无法核对资料日期或本次资料较旧，请核实最新进度。")
    if task.intent == "warning_lookup":
        action = "核实记录的日期、通知及后续处置情况，避免将历史预警直接当作当前风险。"
        prompt = "上次沟通后，哪些困难已经解决？还有哪些支持没有跟上？"
    elif task.known_fields.get("risk_type") in {"graduation_delay", "required_gap", "retake_schedule", "combined"}:
        action = "与教务逐项核对必修课、剩余学分、补修窗口和成绩认定时间，确认后再安排其他事项。"
        prompt = "对照培养方案，哪些课程或毕业环节还没完成？是否有时间冲突？"
    else:
        action = "对照学期记录核实风险信号，区分试算与正式预警，再确认优先处理的课程。"
        prompt = "近期学习节奏发生了哪些变化？哪项困难最希望先解决？"
    return Finding(task.intent, "烽火", detail, action, prompt,
                   "风险资料仍有缺项，请按上述条件逐项核实。" if incomplete or has_unresolved(detail) else "",
                   refs, citations, stamp, focus="先核实学业风险的依据和需要跟进的时间节点。")


def _preview(read: AnalysisRead, context: TurnContext) -> Finding:
    task = read.task
    students = resolve_demo_students(task, context.counselor_id)
    if len(students) != 1 or not context.principal or not context.principal.allows_student(students[0].ref):
        raise PermissionError
    student, = students
    refs = (student.ref,)
    if task.intent == "warning_lookup" or task.known_fields.get("time_range"):
        return _missing(read, reason="联调样例没有该时段的完整记录，请核对原始资料。")
    if task.intent == "career_advice":
        role = student.career_direction
        return Finding(task.intent, "鹏程预览", f"样例求职意向为{student.city}的{role}。",
                       f"核实{role}方向的意愿，带一份岗位说明和一个相关项目案例进行模拟面试。",
                       f"对{student.city}的{role}岗位，您最想尝试哪类工作？", refs=refs,
                       focus="先确认求职意向，并梳理可展示的项目经历。")
    result = demo_student_result(task, student, PLAN_CREDITS.get(student.year))
    if task.intent == "academic_risk":
        if not result.complete:
            return _missing(read)
        return _risk(read, result.text, refs, (), False)
    if task.metric and task.metric != "已获学分":
        return _missing(read, reason=f"样例中未提供{task.metric}，需核对原始成绩单。")
    if task.metric == "已获学分":
        return Finding(task.intent, "学海预览", f"样例累计已获 {student.passed_credits} 学分。",
                       "对照培养方案核实学分认定进度。", "哪些学分还在办理认定？", refs=refs,
                       focus="先核对学分认定进度。")
    course = student.missing_course
    return Finding(task.intent, "学海预览", result.text,
                   f"核对《{course}》的补修安排并制定复习计划。" if course else "对照培养方案核实剩余修读安排。",
                   f"《{course}》学习中有什么困难？" if course else "下一步最需要支持的是哪门课程？",
                   "需核对培养方案。" if not result.complete else "", refs,
                   focus="先确认课程进度和待补修事项。")


async def refresh(read: AnalysisRead, context: TurnContext, harness: Harness | None) -> Finding:
    task = read.task
    ref = task.subject_ref
    if not ref or not context.principal:
        raise PermissionError
    if ref.startswith("preview-"):
        return _preview(read, context) if harness is None else _missing(read, unavailable=True)
    if not ref.startswith("student:") or not context.principal.allows_student(ref.partition(":")[2]):
        raise PermissionError
    if harness is None:
        return _missing(read, unavailable=True)
    if task.intent == "warning_lookup" and harness.record_reader:
        batch = await harness.read_records(task, context.counselor_id, context.request_id)
        if not batch:
            return _missing(read, unavailable=True)
        return _risk(read, batch.text, batch.subject_refs, (), False)
    if fenghuo_purpose(task):
        if not harness.academic:
            return _missing(read, unavailable=True)
        result = (await run_fenghuo([task], harness.academic, context.counselor_id, context.request_id, None))[task.id]
        if not result or result.status == "unavailable":
            return _missing(read, unavailable=True)
        if result.status == "no_evidence" or not result.unique or not result.refs:
            return _missing(read)
        if any(canonical(r) != ref for r in result.refs):
            raise PermissionError
        return _risk(read, result.brief or result.text, tuple(result.refs), tuple(result.citations),
                     result.status == "partial", result.as_of or "")
    if not harness.supports(task):
        return _missing(read, unavailable=True)
    result = await harness.execute(task, context.counselor_id, context.request_id)
    if result.resolution == "unavailable" or any(b.status == "unavailable" for b in result.branches):
        return _missing(read, unavailable=True)
    if len(result.branches) != 1:
        return _missing(read)
    branch, = result.branches
    if canonical(branch.subject_ref) != ref:
        raise PermissionError
    if isinstance(branch.data, AcademicOverview) and task.intent == "academic_review":
        return _academic(read, branch.data, branch.subject_ref)
    if isinstance(branch.data, CareerRecommendation) and task.intent == "career_advice":
        return _career(read, branch.data, branch.subject_ref, context.request_id)
    return _missing(read)
