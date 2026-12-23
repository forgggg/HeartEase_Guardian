"""Authorized counselor reads. The model and stored turn never receive the display contacts."""

import asyncio
import re
from collections.abc import Callable
from typing import Literal

from ..campus_queries import VIEW_LABELS, basic_student_fields, group_read, own_roster_request, student_label
from ..intent.models import IntentSnapshot, IntentTask
from ..moderation.review import mask_model_contacts
from ..progress import StepReporter
from .academic import attendance_facts, course_lines, exam_facts
from .harness import (
    AcademicOverview, CareerService, CounselorProfile, Harness, ServiceUnavailable, execute_bound, student_id_from_ref,
)
from ..common.models import ApprovedReply, HistoryItem, ProgressStage, PublishedTurn, SessionState


def display_phone(value: str | None) -> str:
    """Mask unredacted directory values and never reconstruct already hidden digits."""
    if not value:
        return "未登记"
    phone = re.sub(r"[\s()-]", "", value).removeprefix("+86")
    if re.fullmatch(r"1[0-9*]{10}", phone):
        return f"{phone[:3]}****{phone[-4:]}"
    if re.fullmatch(r"0[0-9*]{9,11}", phone):
        return f"{phone[:3]}****{phone[-3:]}"
    return "****"


def directory_value(value: str | None) -> str:
    if not value:
        return "未登记"
    if re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9（）()·、＋+ /&-]{1,80}", value) and not re.search(r"\d{7}", value):
        return value
    return "待核实"


def display_student_id(value: str) -> str:
    # Explicit campus numbers only. Never display an opaque service key.
    return value if re.fullmatch(r"(?:[0-9]{10}|[0-9]{12})", value) else "未登记"


def display_email(value: str | None) -> str:
    """Never expose a complete mailbox, including when a directory supplies an unmasked value."""
    if not value:
        return "未登记"
    if not re.fullmatch(r"[^@\s]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", value):
        return "已隐藏"
    local, domain = value.split("@")
    prefix = local.split("*", 1)[0] if "*" in local else local[:-1]
    return f"{prefix[:3]}****@{domain}"


def rows_for(fields: dict[str, str]) -> list[str]:
    return [f"{label}　{value}" for label, value in fields.items() if value]


def profile_lines(data: CounselorProfile) -> list[str]:
    school = " · ".join(v for v in (data.school, data.college, data.major, data.degree) if v)
    dates = " · ".join(v for v in (
        data.enroll_year and f"{data.enroll_year} 年入学", data.grad_year and f"毕业年份 {data.grad_year}",
    ) if v)
    lines = [v for v in (school, dates) if v] + rows_for(data.enrollment)
    date = f" · {data.profile_as_of}" if data.profile_as_of else ""
    if date:
        lines.insert(0, ("学籍资料" if data.source_kind == "mysql" else "模拟画像") + date)
    if progress := data.progress:
        gap = max(progress.minimum - progress.earned, 0)
        lines.extend([
            "\n培养方案与毕业进度" + date,
            f"累计学分　已获 {progress.earned} 学分，要求 {progress.minimum} 学分，还差 {gap} 学分",
            "毕业设计　" + progress.thesis,
            "进度核对　" + progress.review,
        ])
    for title, fields in (("校园经历", data.campus), ("奖励与纪律", data.recognition)):
        if fields:
            lines.extend(["\n" + title, *rows_for(fields)])
    experience = rows_for({
        "技能": "、".join(data.skills), "证书": "、".join(data.certificates), "获奖": "、".join(data.awards),
    })
    experience.extend("项目　" + value for value in data.projects)
    experience.extend("实习　" + value for value in data.internships)
    if experience:
        lines.extend(["\n技能与实践", *experience])
    intentions = rows_for({"意向城市": "、".join(data.cities), "意向岗位": "、".join(data.roles)})
    if intentions or data.job_search:
        lines.extend(["\n求职意向与进展", *intentions, *rows_for(data.job_search)])
    return lines


def academic_line(data: AcademicOverview) -> str:
    measures = [
        f"{key} {value:g}" for key, value in (
            ("平均分", data.average_score), ("绩点", data.gpa), ("已获学分", data.earned_credits),
            ("应获学分", data.expected_credits),
        ) if value is not None
    ]
    period = f"{data.term} 学期" if data.term != "unknown" else "学期未标明"
    date = f" · {data.data_as_of[:10]}" if data.data_as_of else ""
    lines = [f"\n学业记录 · {period}{date}", "，".join(measures) or "暂无可核实的成绩"]
    if data.rank:
        lines.append(f"排名记录　{data.rank}（范围未标明）")
    if data.previous_average_score is not None:
        lines.append(f"上期记录平均分　{data.previous_average_score:g}")
    lines.extend(v for v in (attendance_facts(data), exam_facts(data)) if v)
    if data.courses:
        lines.extend([f"\n课程成绩 · {len(data.courses)} 门", *course_lines(data)])
    return "\n".join(lines)


def roster_context(previous: HistoryItem | None) -> Literal["listed", "pending"] | None:
    """Only label the immediate authorized result. No identities enter intent routing."""
    if not previous or not previous.reply or previous.roster_screen:
        return None
    if previous.status == "needs_info":
        # Older clarifications only recorded "intent". Never treat one as a list.
        if {"roster_scope", "query_fields"}.intersection(previous.missing_fields) or (
            "intent" in previous.missing_fields and previous.message
            and (own_roster_request(previous.message) or group_read(previous.message))
        ):
            return "pending"
    if previous.status != "answered" or not previous.protected_subject_refs:
        return None
    if previous.profile_view in {"roster", "directory"} or previous.roster_scope:
        return "listed"
    # V1 rows have no scope marker. Only a bounded group request can identify a one-person list.
    if previous.profile_view and previous.message:
        group = group_read(previous.message)
        if group and group.view == previous.profile_view:
            return "listed"
    return None


async def read_profile(
    task: IntentTask, message: str, owner: str, request_id: str, harness: Harness | None,
    report_stage: Callable[[ProgressStage], None] | None, report_step: StepReporter | None,
    *, previous: HistoryItem | None = None,
) -> PublishedTurn:
    full = task.profile_view == "profile"

    async def unavailable_contacts(refs: list[str]) -> PublishedTurn | None:
        if (not refs or not harness or not getattr(harness.career, "managed_directory", False)
                or task.profile_view not in {"phone", "email", "contacts"}):
            return None
        try:
            await harness.career.check_contact_scope(owner, refs, request_id)
        except PermissionError:
            return PublishedTurn(status="denied")
        except ServiceUnavailable:
            return unavailable_result({"career"})
        return PublishedTurn(
            status="no_evidence", approved_message=message, profile_view=task.profile_view,
            roster_scope=task.roster_scope, protected_subject_refs=refs, session_update=SessionState(),
            reply=ApprovedReply(message_id=request_id, text=f"当前暂无可核验的{VIEW_LABELS[task.profile_view]}资料。"),
        )

    def unavailable_result(failed: set[str]) -> PublishedTurn:
        # Only the current reviewed input can be returned. No student result
        # or session update exists when the lookup could not be completed.
        notice = ("academic_unavailable" if failed == {"academic"}
                  else "directory_unavailable" if failed == {"career"}
                  else "student_services_unavailable")
        return PublishedTurn(status="unavailable", approved_message=message, profile_view=task.profile_view,
                             business_notice=notice)

    if not harness or not (harness.career or full and harness.academic):
        return unavailable_result({"academic", "career"} if full else {"career"})
    if report_stage:
        report_stage("handle_task")
    if report_step:
        report_step("dispatch", "done")
    if task.profile_view == "roster" or task.roster_scope:
        try:
            ids = None
            if task.roster_scope == "previous":
                # Inherit only the immediately preceding verified group. A risk screen
                # can protect more rows than are displayed on one page.
                prior = previous.protected_subject_refs if (
                    previous and previous.reply and previous.status == "answered" and not previous.roster_screen
                ) else []
                ids = {student_id_from_ref(ref) for ref in prior}
                if not ids or None in ids or roster_context(previous) != "listed":
                    return PublishedTurn(
                        status="needs_info", approved_message=message, missing_fields=["student_name"],
                        reply=ApprovedReply(message_id=request_id, text=(
                            "您想查看哪些学生？可以先查「我的学生名单」，也可以直接说明学生姓名和要查的字段。"
                        )),
                    )
            refs = await harness.bound_roster(owner, request_id, ids)
        except PermissionError:
            return PublishedTurn(status="denied")
        except ServiceUnavailable:
            return unavailable_result({"career"})
        if report_stage:
            report_stage("compose_reply")
        if report_step:
            report_step("reply_assembly", "done")
        if gap := await unavailable_contacts(refs):
            return gap
        # The reviewed text is also the only text available to later model turns.
        text = f"您目前可查看 {len(refs)} 名学生。" if refs else "当前可查范围内暂无学生。"
        if refs and task.roster_scope and task.profile_view == "student_id":
            text = f"已核验 {len(refs)} 名学生的查看权限。学号仅在当前工作台展示。"
        elif refs and task.roster_scope and task.profile_view in {"phone", "email", "contacts"}:
            label = VIEW_LABELS[task.profile_view]
            text = f"已核验 {len(refs)} 名学生的查看权限。{label}仅在当前工作台脱敏展示。"
        elif refs and task.profile_view == "directory":
            text = f"学生信息 · 共 {len(refs)} 名学生"
        return PublishedTurn(
            status="answered" if refs else "no_evidence", approved_message=message,
            reply=ApprovedReply(message_id=request_id, text=text), protected_subject_refs=refs,
            profile_view=task.profile_view, roster_scope=task.roster_scope, session_update=SessionState(),
        )
    live_profile = full and getattr(harness.career, "live_directory", False)
    view = task.profile_view
    if view is None and getattr(harness.career, "live_directory", False):
        fields = task.query.requested_fields if task.query else basic_student_fields(message)
        view = {("major",): "major", ("class_name",): "class_name",
                ("class_name", "major"): "class_major"}.get(tuple(fields))
        if not view:
            raise PermissionError
    reads = []
    if harness.career:
        reads.append(execute_bound(harness.career, task, owner, request_id))
    if full and harness.academic and not live_profile:
        academic = task.model_copy(update={"intent": "academic_review", "target": "xuehai", "profile_view": None})
        reads.append(execute_bound(harness.academic, academic, owner, request_id))

    # Services resolve independently within their own scopes. Only the same ID may share a row.
    rows: dict[str, list[str]] = {}
    refs: set[str] = set()
    failed: set[str] = set()
    for execution in await asyncio.gather(*reads):
        if execution.resolution == "ambiguous":
            return PublishedTurn(status="needs_info", approved_message=message, session_update=SessionState(),
                                 profile_view=task.profile_view, missing_fields=["student_id"], reply=ApprovedReply(
                                     message_id=request_id, text="当前范围内有同名学生，请提供学号以确认要查询的学生。"))
        if execution.resolution == "unavailable":
            failed.add(execution.service)
        for branch in execution.branches:
            if branch.status == "unavailable":
                failed.add(execution.service)
            sid = student_id_from_ref(branch.subject_ref)
            if branch.status != "answered" or not sid:
                continue
            refs.add(branch.subject_ref)
            if full and isinstance(branch.data, (AcademicOverview, CounselorProfile)):
                label = f" · {branch.data.class_name}" if branch.data.class_name else ""
                lines = rows.setdefault(sid, ["学生画像" + label])
                if isinstance(branch.data, CounselorProfile):
                    lines.extend(profile_lines(branch.data))
                else:
                    lines.append(academic_line(branch.data))
            elif not full or live_profile:
                rows[sid] = []
    if gap := await unavailable_contacts(sorted(refs)):
        return gap
    unavailable = bool(failed)
    if not rows:
        if unavailable:
            return unavailable_result(failed)
        # An empty authorized lookup does not establish whether the student exists elsewhere.
        return PublishedTurn(
            status="no_evidence", approved_message=message, session_update=SessionState(),
            profile_view=task.profile_view,
            reply=ApprovedReply(message_id=request_id, text="在当前可查范围内未找到匹配学生，请核对姓名。"),
        )
    if report_stage:
        report_stage("compose_reply")
    if report_step:
        report_step("reply_assembly", "done")
    if live_profile or view in {"major", "class_name", "class_major"}:
        text = "已核验学生资料，以下信息仅在当前工作台展示。"
    elif full:
        text = "\n\n".join("\n".join(lines) for lines in rows.values())
        if unavailable:
            text += "\n部分资料暂时无法查询。"
    else:
        text = VIEW_LABELS[task.profile_view]
    subject = "student:" + next(iter(rows)) if len(rows) == 1 and not unavailable else None
    last = task.model_copy(update={"subject_ref": subject, "known_fields": {}}) if subject else None
    return PublishedTurn(
        status="partial" if unavailable else "answered", approved_message=message,
        reply=ApprovedReply(message_id=request_id, text=text),
        protected_subject_refs=sorted(refs), profile_view=view,
        session_update=SessionState(
            subject_ref=subject, intent_snapshot=IntentSnapshot(subject_ref=subject, last_student_task=last),
        ),
    )


async def display_result(
    result: PublishedTurn, career: CareerService | None, owner: str, request_id: str,
) -> PublishedTurn:
    """Called only on delivery, after output review and subject revalidation. No writes to the stored reply."""
    view = result.profile_view
    refs = [ref for ref in result.protected_subject_refs if ref.startswith("pc:")]
    if result.status == "no_evidence" or not result.reply or not view or not refs or not career:
        return result
    field = view
    if view in {"major", "class_name", "class_major"}:
        if len(refs) != 1:
            raise PermissionError
        fields = await career.read_fields(owner, refs[0], request_id, view)
        labels = {"major": "专业", "class_name": "班级"}
        lines = [f"{labels[key]} {directory_value(value)}" for key, value in fields.items()]
        reply = result.reply.model_copy(update={"text": result.reply.text + "\n" + "　".join(lines)})
        return result.model_copy(update={"reply": reply})
    if getattr(career, "managed_directory", False) and view == "profile":
        # There is no verified contact/support feed. Keep the identity projection separate.
        view = "student_id"
    if career.authority and view == "profile":
        grant = career.authority(owner)
        contacts_allowed = grant.permits("contact.read")
        support_allowed = grant.permits("profile.support")
        if not contacts_allowed and not support_allowed:
            view = "student_id"
        elif not contacts_allowed:
            field = "support"
        elif not support_allowed:
            field = "contacts"
    if view in {"roster", "roster_names", "student_id", "directory"}:
        options = {"include_number": True} if getattr(career, "managed_directory", False) and view in {"student_id", "directory"} else {}
        if getattr(career, "live_directory", False) and view == "roster_names":
            options["names_only"] = True
        if getattr(career, "live_directory", False) and result.profile_view == "profile":
            options["include_profile"] = True
        rows = await career.roster(owner, refs, request_id, **options)
        lines = [result.reply.text]
        status = result.status
        contacts = {}
        if (view == "directory" and not getattr(career, "managed_directory", False)
                and career.authority and career.authority(owner).permits("contact.read")):
            try:
                details = await asyncio.gather(*(career.contact(owner, ref, "contacts", request_id) for ref in refs))
                contacts = {item.student_id: item for item in details}
            except ServiceUnavailable:
                status = "partial"
                lines.append("联系方式暂时无法查询。")
        for index, row in enumerate(rows, 1):
            group = "" if view == "roster_names" else row.class_name
            line = f"{index}. {student_label(row.name, group)}"
            if view not in {"roster", "roster_names"}:
                line += "　学号 " + display_student_id(row.student_number or row.student_id)
            if options.get("include_profile"):
                line += f"\n学院 {directory_value(row.college)}　专业 {directory_value(row.major)}"
            if item := contacts.get(row.student_id):
                line += f"\n电话 {display_phone(item.phone)}　邮箱 {display_email(item.email)}"
            lines.append(line)
        reply = result.reply.model_copy(update={"text": "\n".join(lines)})
        return result.model_copy(update={"reply": reply, "status": status})
    lines = [result.reply.text]
    status = result.status
    try:
        contacts = await asyncio.gather(*(career.contact(owner, ref, field, request_id) for ref in refs))
    except ServiceUnavailable:
        status = "partial"
        lines.append("辅导记录暂时无法查询，请稍后重试。" if field == "support" else "联系方式暂时无法查询，请稍后重试。")
    else:
        # This section is appended after the reviewed body has already streamed.
        for item in contacts:
            if view == "profile" or len(contacts) > 1:
                lines.append("")
            identity = " · ".join(v for v in (item.name, item.class_name) if v)
            if view == "profile":
                lines.append(f"{identity}　学号 {display_student_id(item.student_number or item.student_id)}")
            if field in {"profile", "support"} and item.support:
                lines.append("在校生活与辅导记录")
                lines.extend(mask_model_contacts(line) for line in rows_for(item.support))
                lines.append("")
            if field == "support":
                continue
            lines.append(("联系方式 · " if view == "profile" else "") + identity)
            if view != "email":
                lines.append("电话　" + display_phone(item.phone))
            if view != "phone":
                lines.append("邮箱　" + display_email(item.email))
    reply = result.reply.model_copy(update={"text": "\n".join(lines)})
    return result.model_copy(update={"reply": reply, "status": status})
