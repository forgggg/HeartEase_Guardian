"""Translate recognized tasks into a candidate chat reply."""

import asyncio
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from ..campus_queries import named_read, notice_topic
from ..wendian.notices import MockNotices
from ..intent.models import IntentRequest, IntentSnapshot, IntentTask
from ..intent.service import ModelRecognizer, recognize_intent
from ..progress import Step, StepReporter, StepState
from .academic import academic_brief, academic_facts, period_notice, single_metric, unavailable_period
from .career import (
    CareerRecommendation, confirmed_skills, describe_job, format_recommendation, preparation_options,
    profile_summary, verified_draft,
)
from .demo import DEMO_REPLIES, demo_result
from .harness import RECORD_TARGETS, AcademicOverview, Harness, StudentProfile, TaskExecution, student_id_from_ref
from .joint import JointAnswer, compose_joint, wants_draft
from .intent_preview import (
    PLAN_CREDITS, DemoResult, demo_general_result, demo_student_result, resolve_demo_students,
)
from .models import ApprovedReply, Citation, ProgressStage, PublishedTurn, SendMessage, SessionState
from .reply_model import Evidence, ReplyModel, interpret

if TYPE_CHECKING:
    from .main import TurnContext


def format_academic(
    execution: TaskExecution, task: IntentTask, question: str = "", *, allow_brief: bool = True,
) -> tuple[list[str], str, list[str], tuple[str, ...]]:
    if execution.resolution == "no_evidence":
        return ["在当前可查范围内未找到匹配学生，请核对姓名。"], "no_evidence", [], ()
    if execution.resolution == "unavailable":
        return ["学海暂时无法查询学业信息，请稍后重试。"], "unavailable", [], ()

    choices: tuple[str, ...] = ()
    lines: list[str] = []
    visible_refs: list[str] = []
    incomplete = False
    request = named_read(question)
    for branch in execution.branches:
        data = branch.data
        if isinstance(data, StudentProfile) and task.intent == "student_lookup":
            visible_refs.append(branch.subject_ref)
            selected = request.fields if request else question
            profile = [("专业", data.major), ("班级", data.class_name)]
            requested = [(key, value) for key, value in profile if key in selected] or profile
            lines.append("，".join(f"{key}为{value}" if value else f"{key}未提供" for key, value in requested) + "。")
            incomplete |= any(not value for _, value in requested)
            continue
        if not isinstance(data, AcademicOverview):
            lines.append(
                "有一位匹配学生暂无可核验的学业数据。" if branch.status == "no_evidence"
                else "有一位匹配学生的学业查询暂未完成。"
            )
            incomplete = True
            continue
        visible_refs.append(branch.subject_ref)
        source = {"mock": "Mock", "excel": "Excel", "mysql": "MySQL"}[data.source_kind]
        label = f"{data.name}（{data.class_name}）" if data.class_name else data.name
        term = "数据未标明学期" if data.term == "unknown" else f"数据学期 {data.term}"
        fields = [f"{label} · 学海 {source} 联调数据，{term}"]
        if period := unavailable_period(data, task, question):
            prefix = f"{label} · " if len(execution.branches) > 1 or not allow_brief else ""
            lines.append(prefix + period_notice(data, period, question))
            incomplete = True
            continue
        # No unrelated profile fields in the answer or in a free-form summary.
        if request and (focused := single_metric(data, task, question, request.fields)):
            prefix = ""
            if len(request.names) > 1:
                prefix = f"{label} · "
            elif request.distinguish or len(execution.branches) > 1:
                # One queried name. Class alone distinguishes the visible results.
                prefix = f"{data.class_name or data.name} · "
            lines.append(prefix + focused[0])
            incomplete |= focused[1]
            continue
        details, partial, allowed = academic_facts(data, task, question)
        fields.extend(details)
        if len(execution.branches) == 1:
            brief = academic_brief(data, task, question, details, allowed)
            if brief and allow_brief:
                return [brief], "partial" if partial else "answered", visible_refs, ()
            choices = allowed
        lines.append("\n".join(fields))
        incomplete |= partial

    if not visible_refs:
        outcome = "unavailable" if any(branch.status == "unavailable" for branch in execution.branches) else "no_evidence"
    else:
        outcome = "partial" if incomplete else "answered"
    return lines, outcome, visible_refs, choices


def format_career(
    execution: TaskExecution, citations: list[Citation], request_id: str, question: str, *, allow_brief: bool = True,
) -> tuple[list[str], str, list[str], list[str], tuple[str, ...]]:
    if execution.resolution == "no_evidence":
        return ["在当前可查范围内未找到匹配学生，请核对姓名。"], "no_evidence", [], [], ()
    if execution.resolution == "unavailable":
        return ["鹏程暂时无法提供就业推荐，请稍后重试。"], "unavailable", [], [], ()

    lines: list[str] = []
    choices: tuple[str, ...] = ()
    facts: list[str] = []
    visible_refs: list[str] = []
    incomplete = False
    for index, branch in enumerate(execution.branches, start=1):
        data = branch.data
        if not isinstance(data, CareerRecommendation):
            lines.append(
                "有一位匹配学生暂无可用的就业推荐。" if branch.status == "no_evidence"
                else "有一位匹配学生的就业推荐暂未完成。"
            )
            facts.append(lines[-1])
            incomplete = True
            continue
        visible_refs.append(branch.subject_ref)
        text, partial, brief, allowed = format_recommendation(
            data, branch.class_name, f"career:{request_id}:{execution.task_id}:{index}", citations,
            question=question, allow_brief=allow_brief and len(execution.branches) == 1,
            include_cases=bool(re.search(r"往届|案例|校友|去向|升学|相似", question)),
            include_companies=bool(re.search(r"公司|企业|单位|截止|日期", question)),
        )
        lines.append(text)
        facts.append(brief)
        if len(execution.branches) == 1:
            choices = allowed
        incomplete |= partial

    if not visible_refs:
        outcome = "unavailable" if any(branch.status == "unavailable" for branch in execution.branches) else "no_evidence"
    else:
        outcome = "partial" if incomplete else "answered"
    return lines, outcome, visible_refs, facts, choices


def joint_brief(
    question: str, tasks: list[IntentTask], executions: dict[str, TaskExecution], citations: list[Citation],
) -> JointAnswer | None:
    """Short cross-service answers must bind to a single academic record and the same current profile."""
    if (len(tasks) != 2 or len(executions) != 2 or any(t.id not in executions for t in tasks)
            or any(len(e.branches) != 1 or e.branches[0].status != "answered" for e in executions.values())):
        return None
    by_service = {executions[t.id].service: (t, executions[t.id].branches[0].data) for t in tasks}
    if set(by_service) != {"academic", "career"}:
        return None
    task, academic = by_service["academic"]
    _, career = by_service["career"]
    if (not isinstance(academic, AcademicOverview) or not isinstance(career, CareerRecommendation)
            or academic.student_id != career.profile.student_id or unavailable_period(academic, task, question)):
        return None
    profile = career.profile
    if any(student_id_from_ref(e.branches[0].subject_ref) != profile.student_id for e in executions.values()):
        return None
    branch = next(e.branches[0] for e in executions.values() if e.service == "career")
    label = f"{profile.name}（{branch.class_name}）" if branch.class_name else profile.name
    profile_ref = next((c for c in citations if c.type == "career_profile"
                        and c.locator == f"{label} · {profile_summary(profile)}"
                        and c.version == career.dataset_version
                        and c.source_ref.endswith(f":profile:{profile.profile_id}")), None)
    if not profile_ref:
        return None
    if answer := compose_joint(question, task, academic, career, citations, profile_ref,
                               career_first=tasks[0].intent == "career_advice"):
        return answer
    if re.search("排名|毕业|往届|薪资|截止|录用|投递|企业|公司", question):
        return None
    refs = [profile_ref.model_copy(update={"title": "[1] 学生画像"})]
    # For an explicit facts/advice split, keep the record and the cited recommendation
    # in separate sections. No model ranking of facts against suggestions is needed.
    if (not wants_draft(question) and "事实" in question and "建议" in question and re.search("求职|就业", question)
            and not re.search("证书|实习|岗位|案例|方向|面试|短信|发给|转发|对比|风险", question)):
        _, partial, focus = academic_facts(academic, task, question)
        advice = next((item.text.strip() for item in career.advice.items
                       if item.text.strip() and {(r.type, r.id) for r in item.source_refs}
                       == {("profile", profile.profile_id)}), None)
        if (not partial and 1 <= len(focus) <= 3 and academic.term != "unknown"
                and advice and career.status == "complete"):
            facts = "".join(focus)
            return JointAnswer(
                f"已知事实（学海 · {academic.term} 学期）\n{facts}\n\n"
                f"求职建议（鹏程 · {career.as_of} 模拟画像）\n{advice} [1]", refs)
        return None
    if re.search("考勤|缺勤|挂科|绩点", question):
        return None
    if (not wants_draft(question) and "学分" in question and "证书" in question
            and re.search("说明|证明|代表|推断|等于", question)):
        credits = f"{academic.term} 学期已获 {academic.earned_credits:g} 学分。" if academic.earned_credits is not None else ""
        certs = ("画像中记录了" + "、".join(profile.certificates) + "。" if profile.certificates
                 else "现有画像没有提供证书记录，持证情况待核实。")
        return JointAnswer(
            f"不能。{credits}学分只能反映修读情况，不能证明持有岗位要求的证书。"
            f"{certs}[1] 请对照招聘公告逐项核验所需证书和有效期。", refs)
    if (not wants_draft(question) or not re.search("成绩|均分|平均分", question)
            or not re.search("就业|求职|岗位", question) or "学分" in question
            or academic.average_score is None):
        return None
    role, options = preparation_options(career, question)
    if not role or not options:
        return None
    top = career.recruitment.ranked_jobs[0].match
    skills = confirmed_skills(profile, top)
    scope = profile_ref.source_ref.removesuffix(f":profile:{profile.profile_id}")
    job_ref = next((c for c in citations if c.type == "career_job" and c.version == career.dataset_version
                    and c.source_ref == f"{scope}:job:{top.job.job_id}"
                    and c.locator == f"{describe_job(top)} · 符合样例条件"), None)
    if not job_ref or not skills:
        return None
    refs.append(job_ref.model_copy(update={"title": "[2] 招聘岗位"}))
    return JointAnswer(
        f"给学生的草稿（未发送）\n同学你好，你在 {academic.term} 学期的课程平均分是 {academic.average_score:g} 分。"
        f"求职准备可以参考 {career.as_of} 模拟快照中的「{role}」，整理一段能体现 {skills[0]} 技能的项目经历，"
        "写清自己的任务和成果。岗位信息请以最新招聘公告为准。", refs)


async def school_notice(
    message: SendMessage, context: "TurnContext", notices: MockNotices, topic: str,
) -> PublishedTurn:
    try:
        item = await asyncio.to_thread(notices.search, context.counselor_id, topic)
    except PermissionError:
        return PublishedTurn(status="denied")
    except (OSError, KeyError, TypeError, ValueError):
        return PublishedTurn(status="unavailable")
    citations = []
    if item is None:
        text = "当前可查的校级模拟通知中没有找到相关材料。请核对通知标题或关键词。"
    else:
        text = f"《{item.title}》（发布日期 {item.published_on}）\n{item.quote}"
        citations.append(Citation(type="school_notice", source_ref=item.source_ref, title=item.title,
                                  version=item.version, locator=item.locator))
    return PublishedTurn(status="answered" if item else "no_evidence", approved_message=message.message,
                         session_update=SessionState(),
                         reply=ApprovedReply(message_id=context.request_id, text=text, citations=citations))


async def run_intent_turn(
    message: SendMessage, context: "TurnContext", model: ModelRecognizer | None = None,
    harness: Harness | None = None, *, model_first: bool = False, reply_model: ReplyModel | None = None,
    notices: MockNotices | None = None, topic_only: bool = False,
    report_stage: Callable[[ProgressStage], None] | None = None,
    report_step: StepReporter | None = None,
) -> PublishedTurn:
    if message.message in DEMO_REPLIES and not topic_only and not notice_topic(message.message):
        return demo_result(message, context.request_id)
    latest = next((item.reply for item in reversed(context.history) if item.reply and item.status != "needs_info"), None)
    snapshot = context.state.intent_snapshot or IntentSnapshot()
    snapshot = snapshot.model_copy(update={"reply_message_id": latest.message_id if latest else None})
    if report_stage:
        report_stage("recognize_intent")
    result = await recognize_intent(IntentRequest(
        request_id=context.request_id, approved_message=message.message,
        session_snapshot=snapshot, template_hint=message.template_hint,
    ), model=model, model_first=model_first, report_step=report_step, topic_only=topic_only)
    if result.status in {"out_of_scope", "unavailable"}:
        return PublishedTurn(status=result.status, approved_message=message.message)

    if (len(result.tasks) == 1 and result.tasks[0].intent == "policy_lookup"
            and not result.clarification and not result.unrecognized_parts and (topic := notice_topic(message.message))
            and result.tasks[0].known_fields.get("policy_topic") == topic):
        if not notices:
            return PublishedTurn(status="unavailable")
        if report_stage:
            report_stage("handle_task")
        if report_step:
            report_step("dispatch", "done")
        return await school_notice(message, context, notices, topic)

    if (harness and len(result.tasks) == 1 and result.tasks[0].intent == "rewrite_reply"
            and not result.unrecognized_parts and not result.clarification and latest and context.history
            and result.tasks[0].known_fields.get("reply_message_id") == latest.message_id
            and context.history[-1].reply == latest and len(context.history[-1].protected_subject_refs) == 1
            and context.history[-1].protected_subject_refs[0].startswith("pc:")
            and re.search("两句|2句|发给学生|转发给", message.message)):
        return await rewrite_career(message, context, harness, latest, report_stage, report_step)

    record_tasks = [t for t in result.tasks if t.intent in RECORD_TARGETS
                    and not t.missing_fields and not t.depends_on]
    record_results = {}
    if record_tasks:
        if report_stage:
            report_stage("handle_task")
        try:
            if harness:
                batches = await asyncio.gather(*(
                    harness.read_records(task, context.counselor_id, context.request_id) for task in record_tasks
                ))
                record_results = {t.id: batch for t, batch in zip(record_tasks, batches, strict=True)}
        except PermissionError:
            return PublishedTurn(status="denied")

    executed = {}
    if harness:
        ready = [task for task in result.tasks if harness.supports(task) and not task.missing_fields and not task.depends_on]
        if ready and report_stage:
            targets = {task.target for task in ready}
            if targets == {"xuehai", "pengcheng"}:
                report_stage("query_academic_and_career")
            elif targets == {"xuehai"}:
                report_stage("query_academic")
            elif targets == {"pengcheng"}:
                report_stage("query_career")
            else:
                report_stage("handle_task")
        if ready:
            if report_step:
                report_step("dispatch", "done")
            groups: dict[str, list[IntentTask]] = {}
            for task in ready:
                groups.setdefault(task.target, []).append(task)
            batches = await asyncio.gather(*(
                execute_service(harness, group, context, report_step) for group in groups.values()
            ))
            executed = {item.task_id: item for batch in batches for item in batch}

        # Never fill a missing service in a live joint query with the unrelated preview student.
        domains = {"academic_review": "academic", "career_advice": "career"}
        if domains.keys() <= {t.intent for t in result.tasks}:
            for task in result.tasks:
                if (task.intent in domains and task.id not in executed
                        and not task.missing_fields and not task.depends_on):
                    executed[task.id] = TaskExecution(task.id, domains[task.intent], resolution="unavailable")

    completed: dict[tuple[str, str], DemoResult] = {}
    subjects: set[str] = set()
    protected_subjects: set[str] = set()
    evidence: list[Evidence] = []
    citations: list[Citation] = []
    outcomes: list[str] = []
    used_demo = False
    waiting: list[IntentTask] = []
    waiting_ids: set[str] = set()
    lines: list[str] = []
    incomplete = bool(result.unrecognized_parts)
    discussion_attempted = False
    student_tasks: list[IntentTask] = []
    last_policy = snapshot.last_policy
    for task in result.tasks:
        if task.missing_fields or waiting_ids.intersection(task.depends_on):
            waiting.append(task)
            waiting_ids.add(task.id)
            continue
        if task.intent in RECORD_TARGETS:
            batch = record_results.get(task.id)
            if batch is None:
                label = "预警记录" if task.intent == "warning_lookup" else "待办事项"
                lines.append(f"{label}暂时无法查询，请稍后重试。")
                outcomes.append("unavailable")
                incomplete = True
            else:
                lines.append(batch.text)
                protected_subjects.update(batch.subject_refs)
                outcomes.append("answered")
            if task.intent == "warning_lookup":
                discussion_attempted = True
                student_tasks.append(task)
                if batch:
                    subjects.update("student:" + student_id_from_ref(ref) for ref in batch.subject_refs)
            continue
        if execution := executed.get(task.id):
            discussion_attempted = True
            student_tasks.append(task)
            focus_job = ""
            choices = ()
            for branch in execution.branches:
                if branch.data is not None and (student_id := student_id_from_ref(branch.subject_ref)):
                    subjects.add(f"student:{student_id}")
            if execution.service == "career":
                text, outcome, visible_refs, facts, choices = format_career(
                    execution, citations, context.request_id, message.message, allow_brief=len(result.tasks) == 1,
                )
                if (choices and outcome == "answered" and len(execution.branches) == 1
                        and sum(item.service == "career" for item in executed.values()) == 1):
                    data = execution.branches[0].data
                    if isinstance(data, CareerRecommendation):
                        focus_job, skills = preparation_options(data, message.message)
                        if skills:
                            choices = skills
            else:
                text, outcome, visible_refs, choices = format_academic(
                    execution, task, message.message, allow_brief=len(result.tasks) == 1,
                )
                facts = [line.partition(" · ")[-1] for line in text]
            lines.extend(text)
            protected_subjects.update(visible_refs)
            if visible_refs:
                source = "鹏程" if execution.service == "career" else "学海"
                evidence.append(Evidence(task.id, source, "\n\n".join(facts), choices, focus_job))
            outcomes.append(outcome)
            incomplete |= outcome != "answered"
            continue
        used_demo = True
        name = task.known_fields.get("student_name")
        needs_student = "student_identity" in task.data_requirements
        if task.intent == "policy_lookup":
            last_policy = task
        if not needs_student:
            resolved = demo_general_result(task, context)
            lines.append(resolved.text)
            protected_subjects.update(resolved.protected_subject_refs)
            citations.extend(resolved.citations)
            incomplete |= not resolved.complete
            continue
        discussion_attempted = True
        student_tasks.append(task)
        matches = resolve_demo_students(task, context.counselor_id)
        if not matches:
            lines.append("在当前可查范围内未找到匹配学生，请核对姓名。" if name else "当前讨论对象不可查询，请核对姓名。")
            incomplete = True
        for student in matches:
            subjects.add(student.ref)
            protected_subjects.add(student.ref)
            minimum = PLAN_CREDITS.get(student.year)
            if task.depends_on:
                parent = completed.get((task.depends_on[0], student.ref))
                minimum = parent.minimum_credits if parent else None
            resolved = demo_student_result(task, student, minimum)
            completed[task.id, student.ref] = resolved
            lines.append(resolved.text)
            protected_subjects.update(resolved.protected_subject_refs)
            incomplete |= not resolved.complete

    had_results = bool(lines)
    follow_up = result.clarification
    service_only = bool(outcomes) and not used_demo and follow_up is None and not result.unrecognized_parts
    if record_tasks and all(outcome == "unavailable" for outcome in outcomes):
        return PublishedTurn(status="unavailable")
    if service_only and all(outcome == "unavailable" for outcome in outcomes):
        services = {execution.service for execution in executed.values()}
        notice = (
            "career_unavailable" if services == {"career"}
            else "academic_unavailable" if services == {"academic"} else None
        )
        return PublishedTurn(status="unavailable", approved_message=message.message, business_notice=notice)
    if report_stage:
        report_stage("compose_reply")
    if report_step:
        report_step("reply_assembly", "running")
    if follow_up:
        lines.append(follow_up.question)
    if result.unrecognized_parts:
        lines.append("部分请求暂未识别，请单独说明要查询的事项。")
    if not had_results:
        status = "needs_info"
    elif service_only and all(outcome == "no_evidence" for outcome in outcomes):
        status = "no_evidence"
    elif follow_up or incomplete:
        status = "partial"
    else:
        status = "answered"
    if had_results and used_demo and not outcomes:
        lines.insert(0, "以下为本地联调样例。")
    # Keep namesakes in separate, deterministic sections. Never send a mixed profile to the summarizer.
    # Different terms and profiles need their labels. Keep these in the detailed results only.
    brief = (joint_brief(message.message, student_tasks, executed, citations)
             if service_only and len(subjects) == 1 and len(result.tasks) == 2 else None)
    model_inputs = []
    action = None
    if brief:
        lines, citations = [brief.render()], brief.citations
        if brief.action and re.search("建议|指导|准备|面谈|谈话|发展|方向", message.message):
            action = brief.action
            model_inputs = [action]
    elif (service_only and wants_draft(message.message)
          and {t.intent for t in result.tasks} == {"academic_review", "career_advice"}):
        # Do not attach detailed source records to a message intended for forwarding.
        lines = ["暂时无法核实同一位学生的学业记录和岗位依据，未生成或发送草稿。"]
        citations = []
        status = "partial" if status != "no_evidence" else status
    elif (not record_tasks and evidence and len(subjects) == 1 and not used_demo
          and len(evidence) == len(executed) and all(item.choices for item in evidence)
          and len({item.source for item in evidence}) == len(evidence)):
        model_inputs = evidence

    if model_inputs and reply_model and harness:
        visible = await harness.visible_refs(context.counselor_id, protected_subjects, context.request_id)
        if not visible.issuperset(protected_subjects):
            return PublishedTurn(status="denied")
        if report_step:
            report_step("reply_model", "running")
        question = message.message
        for task in result.tasks:
            if name := task.known_fields.get("student_name"):
                question = question.replace(name, "该生")
        summary = await interpret(reply_model, question, model_inputs, context.request_id)
        if brief and action:
            if summary not in action.choices:
                summary = None
            lines[0] = brief.render(summary)
        else:
            heading = "长风解读（岗位来自模拟快照）" if any(e.source == "鹏程" for e in evidence) else "长风解读"
            if summary and wants_draft(message.message):
                heading = "给学生的草稿（未发送）"
                if any(e.source == "鹏程" for e in evidence):
                    summary += "\n岗位仅供参考，具体招聘信息请核对最新公告。"
            lines.insert(0, f"{heading}\n{summary}" if summary else "模型解读暂不可用。以下是已查询到的结果。")
        if report_step:
            report_step("reply_model", "done" if summary else "fallback")
    if report_step:
        report_step("reply_assembly", "done")

    subject_ref = snapshot.subject_ref if protected_subjects else None
    if discussion_attempted:
        unique = len(subjects) == 1 and all(
            len(item.branches) == 1 and item.branches[0].data is not None for item in executed.values()
        )
        subject_ref = next(iter(subjects)) if unique else None
    if any("student_name" in task.missing_fields for task in waiting):
        subject_ref = None
    last_student_task = snapshot.last_student_task if subject_ref else None
    if discussion_attempted:
        last_student_task = student_tasks[0] if len(student_tasks) == 1 and subject_ref else None
        if last_student_task:
            last_student_task = last_student_task.model_copy(update={
                "known_fields": {k: v for k, v in last_student_task.known_fields.items() if k != "student_name"},
                "subject_ref": subject_ref,
            })
    return PublishedTurn(
        status=status, approved_message=message.message,
        reply=ApprovedReply(message_id=context.request_id, text="\n\n".join(lines), citations=citations),
        protected_subject_refs=sorted(protected_subjects),
        missing_fields=follow_up.missing_fields if status == "needs_info" and follow_up else [],
        session_update=SessionState(
            subject_ref=subject_ref,
            intent_snapshot=IntentSnapshot(
                subject_ref=subject_ref, pending_tasks=waiting,
                pending_choice=follow_up.choice if follow_up else None, last_policy=last_policy,
                last_student_task=last_student_task,
            ),
        ),
    )


async def rewrite_career(
    message: SendMessage, context: "TurnContext", harness: Harness, previous: ApprovedReply,
    report_stage: Callable[[ProgressStage], None] | None, report_step: StepReporter | None,
) -> PublishedTurn:
    # No name resolution from the new question. Re-check the exact subject from approved history.
    ref, = context.history[-1].protected_subject_refs
    task = IntentTask(id="career_refresh", target="pengcheng", intent="career_advice", subject_ref=ref)
    if not harness.supports(task):
        return PublishedTurn(status="unavailable")
    if report_stage:
        report_stage("query_career")
    if report_step:
        report_step("dispatch", "done")
    execution, = await execute_service(harness, [task], context, report_step)
    if execution.resolution == "no_evidence":
        return PublishedTurn(status="denied")
    if len(execution.branches) != 1 or execution.branches[0].status == "unavailable":
        return PublishedTurn(status="unavailable")
    branch = execution.branches[0]
    if branch.subject_ref != ref or not isinstance(branch.data, CareerRecommendation):
        return PublishedTurn(status="denied")
    if report_stage:
        report_stage("compose_reply")
    draft = verified_draft(previous, branch.data, branch.class_name)
    if report_step:
        report_step("reply_assembly", "done")
    return PublishedTurn(
        status="answered" if draft else "partial", approved_message=message.message,
        protected_subject_refs=[ref], session_update=context.state,
        reply=ApprovedReply(message_id=context.request_id,
                            text=draft[0] if draft else "无法核实上一条建议对应的岗位，请先更新就业推荐。",
                            citations=draft[1] if draft else []),
    )


async def execute_service(
    harness: Harness, tasks: list[IntentTask], context: "TurnContext", report: StepReporter | None,
) -> list[TaskExecution]:
    academic = tasks[0].target == "xuehai" or tasks[0].intent == "student_lookup"
    step: Step = "academic_call" if academic else "career_call"
    if report:
        report(step, "running")
    executions = await asyncio.gather(*(
        harness.execute(task, context.counselor_id, context.request_id) for task in tasks
    ))
    if not report:
        return executions

    branches = [branch for execution in executions for branch in execution.branches]
    data = [branch.data for branch in branches if branch.data is not None]
    failed = any(item.resolution == "unavailable" for item in executions) or any(
        branch.status == "unavailable" for branch in branches
    )
    missing = any(item.resolution != "resolved" for item in executions) or len(data) != len(branches)
    if not data:
        report(step, "unavailable" if failed else "empty")
        return executions
    report(step, "partial" if missing else "done")
    if academic:
        incomplete = any(
            item.missing_fields or item.term == "unknown" or not item.period_matches
            for item in data if isinstance(item, AcademicOverview)
        )
        report("academic_data", "partial" if incomplete else "done")
    else:
        recommendations = [item for item in data if isinstance(item, CareerRecommendation)]
        report("career_profile", "done")
        for kind, results in (
            ("career_cases", [(item.alumni.status, bool(item.alumni.cases)) for item in recommendations]),
            ("career_jobs", [(item.recruitment.status, bool(
                item.recruitment.eligible_job_count or item.recruitment.pending_job_count
            )) for item in recommendations]),
        ):
            usable = [has_matches for status, has_matches in results if status == "ok"]
            if not usable:
                report(kind, "unavailable")
            elif len(usable) < len(results):
                report(kind, "partial")
            else:
                report(kind, "done" if any(usable) else "empty")
    return executions
