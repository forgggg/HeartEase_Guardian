"""Translate recognized tasks into a candidate chat reply."""

import asyncio
import re
from collections.abc import Callable

from ..campus_queries import NUMBER_READ, basic_student_fields, named_read, notice_topic, without_greeting
from ..wendian.notices import MockNotices
from ..intent.conversation import capability_gap
from ..intent.models import CONVERSATION_INTENTS, IntentRequest, IntentResult, IntentSnapshot, IntentTask, RoutingVersion
from ..intent.rules import continues_student, refers_to_student
from ..intent.service import ModelRecognizer, recognize_intent
from ..moderation.redaction import question_content
from ..progress import Step, StepReporter
from .academic import academic_brief, academic_facts, period_notice, single_metric, unavailable_period
from .career import (
    CareerRecommendation, confirmed_skills, describe_job, format_recommendation, preparation_options,
    profile_summary, verified_draft,
)
from .conversation import ConversationModel, conversation_turn
from .fenghuo import run_fenghuo, screen_citations
from .harness import (
    RECORD_TARGETS, AcademicOverview, Harness, ServiceUnavailable, StudentProfile, TaskExecution, fenghuo_purpose,
    prepare_execution, student_id_from_ref,
)
from .joint import JointAnswer, compose_joint, wants_draft
from .intent_preview import (
    PLAN_CREDITS, DemoResult, demo_general_result, demo_student_result, resolve_demo_students,
)
from ..common.models import ApprovedReply, Citation, ProgressStage, PublishedTurn, SendMessage, SessionState, TurnContext
from .memory import MemoryManager, Observation
from .profile import read_profile
from .reply_model import Evidence, ReplyModel, interpret
from .synthesis import synthesize


def format_academic(
    execution: TaskExecution, task: IntentTask, question: str = "", *, allow_brief: bool = True,
) -> tuple[list[str], str, list[str], tuple[str, ...]]:
    if execution.resolution == "ambiguous":
        return ["当前有同名学生，请先按学号确认学生。"], "no_evidence", [], ()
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
            # A directory-only lookup never borrows the academic-summary permission.
            visible_refs.append(f"pc:{data.student_id}" if data.source_kind == "mysql" else branch.subject_ref)
            selected = (task.query.requested_fields if task.query and not task.profile_view
                        else basic_student_fields(request.fields if request else question))
            profile = [("major", "专业", data.major), ("class_name", "班级", data.class_name)]
            requested = [(key, value) for field, key, value in profile if field in selected]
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
        fields = ([f"{label} · 学海，{term}，截至 {data.data_as_of[:10]}"] if data.source_kind == "mysql"
                  else [f"{label} · 学海 {source} 联调数据，{term}"])
        if period := unavailable_period(data, task, question):
            prefix = f"{label} · " if len(execution.branches) > 1 or not allow_brief else ""
            lines.append(prefix + period_notice(data, period, question))
            incomplete = True
            continue
        # No unrelated profile fields in the answer or in a free-form summary.
        fields_requested = task.metric or (request.fields if request else None)
        if fields_requested and (focused := single_metric(data, task, question, fields_requested)):
            prefix = ""
            if request and len(request.names) > 1:
                prefix = f"{label} · "
            elif (request and request.distinguish) or len(execution.branches) > 1:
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
    if execution.resolution == "ambiguous":
        return ["当前有同名学生，请先按学号确认学生。"], "no_evidence", [], [], ()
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
        f"给学生的草稿（未发送）\n同学您好，您在 {academic.term} 学期的课程平均分是 {academic.average_score:g} 分。"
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
    routing_version: RoutingVersion = "v2",
    conversation_model: ConversationModel | None = None,
    notices: MockNotices | None = None,
    report_stage: Callable[[ProgressStage], None] | None = None,
    report_step: StepReporter | None = None,
) -> PublishedTurn:
    text = question_content(message.message)
    question = without_greeting(text) or text
    # Route the remaining task. The workflow keeps the reviewed wording in history.
    if question and question != message.message:
        message = message.model_copy(update={"message": question})
    latest = next((item.reply for item in reversed(context.history) if item.reply and item.status != "needs_info"), None)
    snapshot = context.state.intent_snapshot or IntentSnapshot()
    snapshot = snapshot.model_copy(update={"reply_message_id": latest.message_id if latest else None})
    if report_stage:
        report_stage("recognize_intent")
    if harness and not harness.allow_demo and re.search(r"(?<!\d)[0-9]{10}(?!\d)", question):
        # Resolve only an exact, single-person directory query after input review.
        # Never pass a literal number to the model, task digest, or pending slots.
        match = NUMBER_READ.fullmatch(question)
        message = message.model_copy(update={"message": re.sub(r"[0-9]{10}", "【编号已隐藏】", question)})
        if not match or not harness.career or (not match[2] and "学号" not in question and not (
                context.history and context.history[-1].missing_fields == ["student_id"])):
            return PublishedTurn(status="needs_info", approved_message=message.message, missing_fields=["intent"],
                                 reply=ApprovedReply(message_id=context.request_id,
                                 text="请明确要查的学号和字段。一次只能按一个学号查询学生资料。"))
        if (match[2] in {"邮箱", "电话", "联系方式"} and context.principal
                and not context.principal.permits("contact.read")):
            return PublishedTurn(status="denied")
        try:
            ref = await harness.career.number_ref(context.counselor_id, match[1], context.request_id)
        except (PermissionError, ServiceUnavailable):
            return PublishedTurn(status="unavailable", business_notice="directory_unavailable")
        if not ref:
            return PublishedTurn(status="no_evidence", approved_message=message.message, session_update=SessionState(),
                                 reply=ApprovedReply(message_id=context.request_id, text="在当前可查范围内未找到匹配学生。"))
        prior_view = (context.history[-1].profile_view if context.history
                      and context.history[-1].missing_fields == ["student_id"] else None)
        view = {"电话": "phone", "邮箱": "email", "联系方式": "contacts"}.get(match[2], "profile")
        if not match[2] and prior_view:
            view = prior_view
        result = IntentResult(status="matched", path="rules", tasks=[IntentTask(
            id="t1", intent="student_lookup", target="data_engine", subject_ref=ref, profile_view=view,
        )])
    else:
        result = await recognize_intent(IntentRequest(
            request_id=context.request_id, approved_message=message.message,
            session_snapshot=snapshot, template_hint=message.template_hint,
            roster_context=context.roster_context, routing_version=routing_version,
        ), model=model, model_first=model_first, report_step=report_step)
    # No student identifiers are carried through a failed recheck. Distinguish a
    # dependent follow-up from an independent question that can still proceed.
    if context.context_unavailable and (
        any(t.roster_scope == "previous" for t in result.tasks)
        or result.clarification and (
            result.path == "session" or "reply_reference" in result.clarification.missing_fields
            or "roster_scope" in result.clarification.missing_fields
            or ("student_name" in result.clarification.missing_fields
                and (refers_to_student(question) or continues_student(question)))
        )
    ):
        return PublishedTurn(status="unavailable")
    if result.status == "unavailable" and routing_version == "v2" and result.issue == "conflict":
        return PublishedTurn(
            status="needs_info", approved_message=message.message, missing_fields=["intent"],
            session_update=SessionState(),
            reply=ApprovedReply(message_id=context.request_id,
                                text="还无法确定查询范围。请说明要回顾本次会话，还是查询学生，并补充具体事项。"),
        )
    if result.status == "unavailable":
        notice = {"model_unavailable": "intent_unavailable", "invalid_candidate": "intent_unconfirmed"}.get(result.issue)
        return PublishedTurn(status="unavailable", approved_message=message.message, business_notice=notice)
    if result.status == "out_of_scope":
        return PublishedTurn(status=result.status, approved_message=message.message,
                             business_notice=capability_gap(message.message))

    if result.tasks and (analysis := result.tasks[0].synthesis):
        if context.prepare_synthesis is None:
            return PublishedTurn(status="unavailable")
        if report_stage:
            report_stage("select_evidence")
        plan = await context.prepare_synthesis(analysis)
        if isinstance(plan, PublishedTurn):
            return plan
        return await synthesize(analysis, plan, message.message, context, harness, reply_model,
                                report_stage, report_step)
    if result.tasks and (query := result.tasks[0].history_query):
        if context.lookup_questions is None:
            return PublishedTurn(status="unavailable")
        if report_stage:
            report_stage("query_history")
        return await context.lookup_questions(query)
    if result.tasks and (operation := result.tasks[0].session_query):
        if context.session_operation is None:
            return PublishedTurn(status="unavailable")
        if report_stage:
            report_stage("restore_topic" if operation.operation == "restore" else
                         "summarize_session" if result.tasks[0].intent == "session_summary" else "query_history")
        selected = await context.session_operation(operation)
        if isinstance(selected, PublishedTurn):
            return selected
        # The authorized descriptor supplies only the requested task and subject.
        # Discard the active topic, and never replay the old user text as instructions.
        result, snapshot, latest = selected, IntentSnapshot(), None
        reply_model = None
    manager = harness.memory if harness else MemoryManager()
    manager.bind_ids(result, snapshot, context.request_id)
    observations: dict[str, Observation] = {}
    try:
        published = await _dispatch(
            message, context, result, snapshot, latest, observations, harness, reply_model, conversation_model,
            notices, report_stage, report_step,
        )
    except PermissionError:
        return PublishedTurn(status="denied")
    manager.capture(result, snapshot, published)
    published.task_updates = manager.deltas(result, snapshot, published, observations)
    return published


async def _dispatch(
    message: SendMessage, context: TurnContext, result: IntentResult, snapshot: IntentSnapshot,
    latest: ApprovedReply | None, observations: dict[str, Observation], harness: Harness | None,
    reply_model: ReplyModel | None, conversation_model: ConversationModel | None, notices: MockNotices | None,
    report_stage: Callable[[ProgressStage], None] | None, report_step: StepReporter | None,
) -> PublishedTurn:
    if result.tasks and result.tasks[0].intent in CONVERSATION_INTENTS:
        if report_stage:
            report_stage("compose_reply")
        return await conversation_turn(result, message.message, context.request_id, conversation_model, report_step)

    # A scope question may already have a confirmed field, even when there is
    # no runnable task. Do not ask for more identifiers for an unavailable field.
    pending = result.clarification.pending if result.clarification else None
    if (pending and pending.topic == "student_lookup" and context.principal
            and not context.principal.permits("contact.read")
            and ({"phone", "email"}.intersection(pending.confirmed_fields)
                 or pending.scope == "previous_group" and pending.missing_fields == ("query_fields",))):
        return PublishedTurn(status="denied")
    plan = prepare_execution(result.tasks, context.principal)

    if len(result.tasks) == 1 and (focus := result.tasks[0].screen_focus):
        if not harness or not harness.academic:
            return PublishedTurn(status="unavailable", approved_message=message.message, roster_screen=True,
                                 business_notice="academic_unavailable")
        if report_step:
            report_step("dispatch", "done")
        if report_stage:
            report_stage("screen_roster")
        try:
            batch = await harness.academic.screen(context.counselor_id, context.request_id, focus)
            refs = await asyncio.to_thread(screen_citations, batch, result.tasks[0].screen_page)
        except PermissionError:
            return PublishedTurn(status="denied")
        except (ValueError, ServiceUnavailable):
            return PublishedTurn(status="unavailable", approved_message=message.message, roster_screen=True,
                                 business_notice="academic_unavailable")
        if report_stage:
            report_stage("compose_reply")
        text, labels = batch.summary(page=result.tasks[0].screen_page)
        return PublishedTurn(
            status="partial" if batch.incomplete else "answered", approved_message=message.message,
            session_update=SessionState(), protected_subject_refs=batch.refs, roster_screen=True, screen_labels=labels,
            reply=ApprovedReply(message_id=context.request_id, text=text, citations=refs),
        )

    # Standalone intent preview has only the scoped demo roster. Never substitute
    # demo data for a failed service, and never emulate a contact lookup.
    live_directory = harness and getattr(harness.career, "live_directory", False)
    if (len(result.tasks) == 1 and result.tasks[0].intent == "student_lookup"
            and (result.tasks[0].profile_view or live_directory and not result.tasks[0].missing_fields)
            and (harness is not None or result.tasks[0].profile_view != "profile")
            and not result.clarification and not result.unrecognized_parts and not result.tasks[0].depends_on):
        return await read_profile(
            result.tasks[0], message.message, context.counselor_id, context.request_id,
            harness, report_stage, report_step, previous=context.history[-1] if context.history else None,
        )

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
            and context.history[-1].reply == latest and not context.history[-1].profile_view
            and len(context.history[-1].protected_subject_refs) == 1
            and context.history[-1].protected_subject_refs[0].startswith("pc:")
            and re.search("两句|2句|发给学生|转发给", message.message)):
        return await rewrite_career(message, context, harness, latest, report_stage, report_step)

    risk_tasks = [
        t for t in plan.runnable if harness and harness.academic and fenghuo_purpose(t)
        and not (t.intent == "warning_lookup" and harness.record_reader is not None)
    ]
    risk_ids = {t.id for t in risk_tasks}
    record_tasks = [t for t in plan.runnable if t.intent in RECORD_TARGETS and t.id not in risk_ids
                    and not t.depends_on]
    risk_results = {}
    record_results = {}
    executed = {}
    if harness:
        groups: dict[str, list[IntentTask]] = {}
        for task in plan.runnable:
            if task.id not in risk_ids and harness.supports(task) and not task.depends_on:
                groups.setdefault(task.target, []).append(task)
        if report_step and (risk_tasks or groups or record_tasks):
            report_step("dispatch", "done")
        if report_stage and (groups or record_tasks):
            stage = {
                frozenset({"xuehai", "pengcheng"}): "query_academic_and_career",
                frozenset({"xuehai"}): "query_academic",
                frozenset({"pengcheng"}): "query_career",
            }.get(frozenset(groups), "handle_task")
            report_stage(stage)

        # Never launch a dependent read on its own. Fenghuo resolves its policy/risk
        # pair in the same authorized student branch. Other domains can run concurrently.
        try:
            async with asyncio.TaskGroup() as work:
                risk_job = work.create_task(run_fenghuo(
                    risk_tasks, harness.academic, context.counselor_id, context.request_id, report_stage,
                )) if risk_tasks else None
                records = {task.id: work.create_task(harness.read_records(
                    task, context.counselor_id, context.request_id,
                )) for task in record_tasks}
                batches = [work.create_task(execute_service(harness, group, context, report_step))
                           for group in groups.values()]
        except* PermissionError as exc:
            raise PermissionError from exc
        risk_results = risk_job.result() if risk_job else {}
        record_results = {key: job.result() for key, job in records.items()}
        executed = {item.task_id: item for job in batches for item in job.result()}

        # Never fill a missing service in a live joint query with the unrelated preview student.
        domains = {"academic_review": "academic", "career_advice": "career"}
        if domains.keys() <= {t.intent for t in result.tasks}:
            for task in result.tasks:
                if (task.intent in domains and task.id not in executed and task.id not in risk_results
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
    lines: list[str] = []
    incomplete = bool(result.unrecognized_parts)
    discussion_attempted = False
    student_tasks: list[IntentTask] = []
    last_policy = None if result.context_relation == "cancellation" else snapshot.last_policy
    for task in result.tasks:
        if task.id in plan.waiting:
            observations[task.id] = Observation("needs_info")
            waiting.append(task)
            continue
        if task.id in risk_results:
            discussion_attempted = True
            student_tasks.append(task)
            if task.intent == "policy_lookup":
                last_policy = task
            risk = risk_results[task.id]
            if risk is not None:
                observations[task.id] = Observation(risk.status, risk.refs, risk.citations,
                                                    unique=risk.unique, as_of=risk.as_of)
                lines.append(risk.text)
                protected_subjects.update(risk.refs)
                subjects.update("student:" + student_id_from_ref(ref) for ref in risk.refs)
                citations.extend(c for c in risk.citations if c not in citations)
                outcomes.append(risk.status)
                incomplete |= risk.status != "answered"
            elif task.depends_on:
                # The fused policy/risk service returned a single, same-subject result for both tasks.
                observations[task.id] = observations[task.depends_on[0]]
            continue
        if task.intent in RECORD_TARGETS:
            batch = record_results.get(task.id)
            observations[task.id] = Observation("answered", batch.subject_refs) if batch else Observation("unavailable")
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
            start = len(citations)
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
            versions = {d.data_as_of if isinstance(d, AcademicOverview) else d.dataset_version
                        for branch in execution.branches if isinstance((d := branch.data),
                                                                       (AcademicOverview, CareerRecommendation))}
            observations[task.id] = Observation(
                outcome, visible_refs, citations[start:], next(iter(versions)) if len(versions) == 1 else None,
                unique=len(execution.branches) == 1,
                as_of=(str(data.as_of) if len(execution.branches) == 1
                       and isinstance((data := execution.branches[0].data), CareerRecommendation) else None),
            )
            protected_subjects.update(visible_refs)
            if visible_refs:
                source = "鹏程" if execution.service == "career" else "学海"
                evidence.append(Evidence(task.id, source, "\n\n".join(facts), choices, focus_job))
            outcomes.append(outcome)
            incomplete |= outcome != "answered"
            continue
        if harness and not harness.allow_demo:
            observations[task.id] = Observation("no_evidence")
            lines.append("当前没有可核验的业务资料。")
            outcomes.append("no_evidence")
            incomplete = True
            continue
        used_demo = True
        name = task.known_fields.get("student_name")
        needs_student = "student_identity" in task.data_requirements
        if task.intent == "policy_lookup":
            last_policy = task
        if not needs_student:
            resolved = demo_general_result(task, context)
            observations[task.id] = Observation("answered" if resolved.complete else "partial",
                                               resolved.protected_subject_refs, resolved.citations)
            lines.append(resolved.text)
            protected_subjects.update(resolved.protected_subject_refs)
            citations.extend(resolved.citations)
            incomplete |= not resolved.complete
            continue
        discussion_attempted = True
        student_tasks.append(task)
        matches = resolve_demo_students(task, context.counselor_id)
        if context.principal:
            matches = [s for s in matches if context.principal.allows_student(s.ref)]
        if not matches:
            lines.append("在当前可查范围内未找到匹配学生，请核对姓名。" if name else "当前讨论对象不可查询，请核对姓名。")
            incomplete = True
        complete = True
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
            complete &= resolved.complete
        observations[task.id] = Observation(
            "no_evidence" if not matches else "answered" if complete else "partial",
            [s.ref for s in matches], unique=len(matches) == 1,
        )

    had_results = bool(lines)
    follow_up = result.clarification
    service_only = bool(outcomes) and not used_demo and follow_up is None and not result.unrecognized_parts
    if record_tasks and not used_demo and not follow_up and all(outcome == "unavailable" for outcome in outcomes):
        return PublishedTurn(status="unavailable")
    if service_only and all(outcome == "unavailable" for outcome in outcomes):
        services = {execution.service for execution in executed.values()}
        notice = (
            "career_unavailable" if services == {"career"}
            else "academic_unavailable" if services == {"academic"}
            else "student_services_unavailable" if services == {"academic", "career"} else None
        )
        return PublishedTurn(status="unavailable", approved_message=message.message, business_notice=notice)
    if report_stage:
        report_stage("compose_reply")
    if report_step:
        report_step("reply_assembly", "running")
    if follow_up:
        lines.append(follow_up.question)
    if result.unrecognized_parts:
        lines.append({
            "model_unavailable": "其余问题暂时无法识别，请稍后重试。",
            "unsupported": "其余操作尚未接入，本轮未执行。",
            "conflict": "其余问题的查询对象或条件还不明确，请单独说明要查谁、查什么。",
            "invalid_candidate": "其余问题未能可靠识别，请单独说明要查询的事项。",
        }.get(result.issue, "部分请求暂未识别，请单独说明要查询的事项。"))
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
    elif (not record_tasks and not risk_results and evidence and len(subjects) == 1 and not used_demo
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
        unique &= all(r.unique for r in risk_results.values() if r is not None)
        subject_ref = next(iter(subjects)) if unique else None
    manager = harness.memory if harness else MemoryManager()
    return PublishedTurn(
        status=status, approved_message=message.message,
        reply=ApprovedReply(message_id=context.request_id, text="\n\n".join(lines), citations=citations),
        protected_subject_refs=sorted(protected_subjects),
        missing_fields=follow_up.missing_fields if status == "needs_info" and follow_up else [],
        session_update=manager.task_update(
            snapshot, subject_ref=subject_ref, student_tasks=student_tasks, waiting=waiting,
            choice=follow_up.choice if follow_up else None, last_policy=last_policy,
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
    if execution.resolution == "ambiguous":
        return ["当前有同名学生，请先按学号确认学生。"], "no_evidence", [], ()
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
