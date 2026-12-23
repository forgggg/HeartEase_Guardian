"""Revalidate students, citations and delivery-only fields on every read and replay."""

import asyncio
from dataclasses import dataclass

from starlette.concurrency import run_in_threadpool

from ..changfeng.career import CAREER_CITATION_TYPES
from ..changfeng.fenghuo import policy_citations
from ..changfeng.harness import (
    AcademicService,
    CareerService,
    Harness,
    ServiceUnavailable,
)
from ..changfeng.intent_preview import SCOPES
from ..changfeng.profile import display_result
from ..fenghuo.program import visible_plans
from ..wendian.notices import MockNotices
from ..xh.app.domain.fenghuo_policy import risk_policy
from .config import Settings
from .identity import (
    Authentication,
    Login,
)
from .models import (
    ChatHistory,
    CitationCheck,
    HistoryItem,
    PublishedTurn,
)
from .store import ChatStore, Turn

NOTICES = {
    "revise": "请修改提问后重新发送。",
    "blocked": "这条消息或回复暂时无法展示。",
    "out_of_scope": "我目前无法直接完成这项操作。您可以告诉我想达到的目的，我可以帮您梳理步骤或起草文字。",
    "denied": "当前没有权限查看该结果。",
    "no_evidence": "暂未找到可用的依据。",
    "unavailable": "服务暂时不可用，请稍后重新发送。",
}
REVIEW_NOTICES = {
    ("revise", "remove_contact"): "请删去完整手机号或邮箱，保留要咨询的事项后重新发送。",
    ("revise", "contact_context_needed"): "联系方式已隐藏。请补充学生姓名或要咨询的具体事项。",
    ("revise", "roster_scope"): "可查询自己所带学生的姓名、班级和学号。暂不支持查看全校名单、公开或导出名单。",
    ("revise", "remove_personal_data"): "请说明您要查询的对象和使用这些信息的目的。",
    ("revise", "clarify_context"): "请补充您想查询的对象或具体事项，再试一次。",
    ("blocked", "policy_risk"): "这条提问或答复未通过内容安全审核，已停止处理。",
    ("blocked", "safety_unresolved"): "复核后仍无法确认内容安全，已停止处理。",
    ("unavailable", "review_unavailable"): "内容审核暂不可用，请稍后重新发送。",
}
BUSINESS_NOTICES = {
    "booking_unsupported": "我不能直接下单或预订。您可以告诉我行程和时间，我可以帮您整理出行清单。",
    "schedule_unsupported": "我还不能预约场地或修改日程、待办。这次没有做任何更改。您可以告诉我时间和主题，我可以帮您拟一份日程安排。",
    "delivery_unsupported": "我还不能代发或发布消息，消息尚未发出。我可以先帮您起草一份可复制的通知。",
    "live_unavailable": "我目前无法查询实时数据。您可以提供查到的信息，我可以帮您解读或整理成提醒。",
    "generation_unavailable": "暂时无法生成这段内容，请稍后重试。",
    "academic_unavailable": "学海暂时无法查询学业信息，请稍后重试。",
    "career_unavailable": "鹏程暂时无法提供就业推荐，请稍后重试。",
    "directory_unavailable": "鹏程暂时无法查询学生资料，请稍后重试。",
    "student_services_unavailable": "学海和鹏程暂时无法查询学生资料，请稍后重试。",
    "intent_unavailable": "意图识别服务暂时不可用，本次未执行查询，请稍后重试。",
    "intent_unconfirmed": "暂时无法确认查询条件。请说明要查的对象和具体事项。",
    "history_unavailable": "暂时无法核实这条历史消息的查看权限，请稍后重试。",
}


@dataclass(kw_only=True)
class HistoryService:
    auth: Authentication
    storage: ChatStore
    config: Settings
    harness: Harness | None
    academic: AcademicService | None
    career: CareerService | None
    intent_enabled: bool
    notices: MockNotices | None
    check_citations: CitationCheck | None

    async def read(self, login: Login, session_id: str) -> ChatHistory:
        owner = login.principal.actor_id
        snapshot = await run_in_threadpool(self.storage.snapshot, owner, session_id)
        self.auth.check(login)
        items = await self.history_items(owner, snapshot.history, session_id, for_display=True)
        return ChatHistory(session_id=session_id, version=snapshot.version, items=items)

    async def check_subjects(self, owner_id: str, refs: set[str], request_id: str, *, history: bool) -> set[str]:
        preview = {ref for ref in refs if ref.startswith("preview-")}
        visible = preview & SCOPES.get(owner_id, frozenset()) if self.intent_enabled else set()
        if visible:
            visible = set(filter(self.auth.authority(owner_id).allows_student, visible))
        real = refs - preview
        available = tuple(service.namespace for service in self.harness.services.values()) if self.harness else ()
        if any(not ref.startswith(available) for ref in real):
            raise ServiceUnavailable
        if real:
            visible.update(await self.harness.visible_refs(owner_id, real, request_id, history=history))
        return visible

    async def visible_result(
        self, owner_id: str, result: PublishedTurn, request_id: str, visible_subjects: set[str] | None = None,
    ) -> PublishedTurn:
        # Never echo the question, task state, progress or citations on a denial.
        principal = self.auth.authority(owner_id)
        if self.config.data_source in {"mysql", "yiban"} and (result.protected_subject_refs or result.profile_view):
            if result.grant_revision != principal.revision:
                return PublishedTurn(status="denied")
        if result.memory_sources:
            # Revalidate the originals, including operation permissions and citations.
            # Never request delivery-only directory fields for a recap.
            sources = await run_in_threadpool(self.storage.sources, owner_id, request_id, result.memory_sources)
            if len(sources) != len(result.memory_sources) or any(not result.can_reference(s.result) for s in sources):
                return PublishedTurn(status="denied")
            checked = await self.history_items(owner_id, sources, request_id)
            if any(item.status == "denied" for item in checked):
                return PublishedTurn(status="denied")
            if any(not item.reply for item in checked):
                raise ServiceUnavailable
        # Pre-migration screening turns had no marker. They used a fixed, local report heading.
        screened = result.roster_screen or (result.reply and result.reply.text.startswith("烽火联调 · "))
        if result.status == "denied" or (
            result.profile_view in {"phone", "email", "contacts"} and not principal.permits("contact.read")
        ) or (screened and not principal.permits("risk.screen")):
            return PublishedTurn(status="denied")
        refs = set(result.protected_subject_refs)
        if refs:
            if visible_subjects is None:
                visible_subjects = await self.check_subjects(owner_id, refs, request_id, history=False)
            if not refs.issubset(visible_subjects):
                return PublishedTurn(status="denied")
        if result.reply and result.reply.citations:
            # Career citations belong to the already revalidated recommendation snapshot.
            other = [c for c in result.reply.citations if not (
                self.career and any(ref.startswith("pc:") for ref in refs)
                and c.type in CAREER_CITATION_TYPES and c.source_ref.startswith("career:")
            )]
            school = [c for c in other if c.type == "school_notice"]
            risk_refs = [c for c in other if c.type == "risk_policy"]
            if risk_refs:
                policy = await run_in_threadpool(risk_policy)
                allowed = policy_citations(policy, tuple(policy))
                if not any(r.startswith("xh:") for r in refs) or any(c not in allowed for c in risk_refs):
                    return PublishedTurn(status="denied")
                other = [c for c in other if c.type != "risk_policy"]
            plans = [c for c in other if c.type == "graduation_plan"]
            if plans:
                if not self.intent_enabled or not self.academic:
                    raise ServiceUnavailable
                try:
                    ids = {ref.removeprefix("xh:") for ref in refs if ref.startswith("xh:")}
                    verified = await run_in_threadpool(visible_plans, ids)
                except (KeyError, OSError, ValueError, TypeError) as exc:
                    raise ServiceUnavailable from exc
                if any((c.version, c.title, c.locator, c.source_ref, c.quote) not in verified for c in plans):
                    return PublishedTurn(status="denied")
                other = [c for c in other if c.type != "graduation_plan"]
            if school:
                if not self.intent_enabled or self.notices is None:
                    raise ServiceUnavailable
                try:
                    allowed = await run_in_threadpool(self.notices.visible, owner_id, school)
                except Exception as exc:
                    raise ServiceUnavailable from exc
                if allowed is not True:
                    return PublishedTurn(status="denied")
                other = [c for c in other if c.type != "school_notice"]
            if other:
                if self.check_citations is None:
                    raise ServiceUnavailable
                try:
                    allowed = await asyncio.wait_for(self.check_citations(owner_id, other), self.config.turn_timeout_seconds)
                except Exception as exc:
                    raise ServiceUnavailable from exc
                if type(allowed) is not bool:
                    raise ServiceUnavailable
                if not allowed:
                    return PublishedTurn(status="denied")
        return result

    async def history_item(
        self, owner_id: str, turn: Turn, visible_subjects: set[str] | None = None,
        *, for_display: bool = False,
    ) -> HistoryItem:
        if turn.result is None:
            raise ValueError("未发布的轮次不能进入历史")
        try:
            result = await self.visible_result(owner_id, turn.result, turn.request_id, visible_subjects)
            if for_display and result.profile_view and result.reply:
                try:
                    result = await display_result(result, self.career, owner_id, turn.request_id)
                except ServiceUnavailable:
                    # Visibility was just rechecked. Omit the undeliverable reply,
                    # but keep the reviewed question for this authorized read only.
                    result = PublishedTurn(status="unavailable", approved_message=result.approved_message,
                                           business_notice="directory_unavailable")
        except PermissionError:
            await run_in_threadpool(self.storage.redact_revoked, owner_id, turn)
            result = PublishedTurn(status="denied")
        except ServiceUnavailable:
            result = PublishedTurn(status="unavailable", business_notice="history_unavailable")
        else:
            if result.status == "denied" and turn.result.status != "denied":
                await run_in_threadpool(self.storage.redact_revoked, owner_id, turn)
        notice = REVIEW_NOTICES.get((result.status, result.review_reason))
        notice = notice or BUSINESS_NOTICES.get(result.business_notice) or NOTICES.get(result.status)
        if self.auth.directory_enabled:
            if result.status == "denied":
                notice = "当前没有权限查看该结果。此联调账号仅可查询本人所带学生的姓名、学号、学院、专业和班级。"
            elif result.business_notice == "directory_unavailable":
                notice = "远端学生目录暂时无法查询，请稍后重试。"
        return HistoryItem(
            session_id=turn.session_id,
            request_id=turn.request_id,
            client_message_id=turn.client_message_id,
            status=result.status,
            derived=bool(result.memory_sources),
            message=result.approved_message,
            profile_view=result.profile_view,
            roster_scope=result.roster_scope,
            roster_screen=result.roster_screen,
            reply=result.reply,
            missing_fields=result.missing_fields,
            processing_steps=result.processing_steps if result.status != "denied" else [],
            protected_subject_refs=result.protected_subject_refs,
            notice=notice if result.reply is None else None,
            message_code="contact_context_needed" if result.review_reason == "contact_context_needed" else None,
        )

    async def history_items(
        self, owner_id: str, turns: list[Turn], request_id: str, *, for_display: bool = False,
    ) -> list[HistoryItem]:
        refs = {ref for turn in turns if turn.result for ref in turn.result.protected_subject_refs}
        try:
            visible = await self.check_subjects(owner_id, refs, request_id, history=True)
        except ServiceUnavailable:
            # Retry separately so an outage in one service cannot erase another service’s records.
            visible = None
        if for_display and visible is not None and any(turn.result and turn.result.profile_view for turn in turns):
            # Contact reads share the service concurrency limit. Keep turn order without serial network waits.
            return list(await asyncio.gather(*(
                self.history_item(owner_id, turn, visible, for_display=True) for turn in turns
            )))
        return [await self.history_item(owner_id, turn, visible, for_display=for_display) for turn in turns]
