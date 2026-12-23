"""Run one authenticated message through input review, dispatch and publication."""

import asyncio
import logging
import re
from dataclasses import dataclass

from starlette.concurrency import run_in_threadpool

from ..changfeng.demo import demo_result
from ..changfeng.harness import Harness
from ..changfeng.memory import MemoryManager
from ..changfeng.conversation import ConversationModel
from ..changfeng.reply_model import ReplyModel
from ..changfeng.turn import run_intent_turn
from ..intent.conversation import is_standalone_topic
from ..intent.service import ModelRecognizer
from ..moderation.review import ContentReviewer, ReviewRequest
from ..performance import measure_turn, record_step
from ..progress import Step, StepReporter, StepState, StepUpdate
from ..wendian.notices import MockNotices
from .config import Settings
from .history import HistoryService
from .memory import MemoryService
from .model_policy import IDENTIFIER
from .identity import (
    Authentication,
    AuthFailure,
    Login,
)
from .models import (
    ProgressStage,
    PublishedTurn,
    SendMessage,
    SessionState,
    TurnContext,
    TurnHandler,
)
from .store import ChatStore, Turn

logger = logging.getLogger(__name__)
ProgressEvent = ProgressStage | StepUpdate


class TurnProgress:
    """Wake every local stream on a new step or a persisted result, including reconnects."""

    def __init__(self) -> None:
        self.events: list[ProgressEvent] = []
        self.changed = asyncio.Event()
        self.finished = False

    def append(self, event: ProgressEvent) -> None:
        self.events.append(event)
        self.changed.set()

    def finish(self) -> None:
        self.finished = True
        self.changed.set()


@dataclass(kw_only=True)
class ChatWorkflow:
    auth: Authentication
    config: Settings
    storage: ChatStore
    history: HistoryService
    reviewer: ContentReviewer
    handle_turn: TurnHandler | None
    harness: Harness | None
    intent_enabled: bool
    demo_enabled: bool
    intent_model: ModelRecognizer | None
    reply_model: ReplyModel | None
    conversation_model: ConversationModel | None
    notices: MockNotices | None
    active_stages: dict[str, TurnProgress]

    async def review_output(self, turn: Turn, result: PublishedTurn, report_step: StepReporter) -> PublishedTurn:
        reply = result.reply
        if reply is None:
            return result
        content = {"text": reply.text}
        for index, citation in enumerate(reply.citations):
            for field, value in citation.model_dump(include={"title", "locator", "version", "quote"}, exclude_none=True).items():
                content[f"citations.{index}.{field}"] = value
        content.update({f"missing_fields.{index}": field for index, field in enumerate(result.missing_fields)})
        reviewed = await self.reviewer.review(ReviewRequest(
            turn.request_id, "output", content, approved_question=result.approved_message,
            student_id_scope=(result.roster_scope or "individual")
            if result.profile_view == "student_id" and result.protected_subject_refs and result.status == "answered"
            else None,
            directory_view=result.profile_view if (
                result.status == "answered" and result.protected_subject_refs
                and (result.profile_view in {"roster", "roster_names"}
                     or result.roster_scope and result.profile_view in {"phone", "email", "contacts"})
            ) else None,
        ), report_step=report_step)
        if reviewed.approved_content is None:
            return PublishedTurn(
                status="unavailable" if reviewed.decision == "unavailable" else "blocked",
                approved_message=None if result.protected_subject_refs else result.approved_message,
                review_reason=reviewed.reason_code,
            )
        if any(reviewed.approved_content.get(k) != v for k, v in content.items() if k.startswith("citations.")):
            # A citation must match its source exactly. Do not publish a rewritten quote.
            return PublishedTurn(status="blocked", approved_message=None if result.protected_subject_refs else result.approved_message)
        text = reviewed.approved_content["text"]
        if result.screen_labels:
            # The reviewer sees numbered entries only. Bind strictly validated labels to their own lines.
            labels = result.screen_labels
            text = re.sub(r"^学生([1-9]\d?)(?= · )", lambda m: labels[int(m[1]) - 1], text, flags=re.MULTILINE)
        return result.model_copy(update={
            "reply": reply.model_copy(update={"text": text}),
            "missing_fields": [reviewed.approved_content[f"missing_fields.{i}"]
                               for i in range(len(result.missing_fields))],
        })

    async def process(self, login: Login, turn: Turn, message: SendMessage, stages: TurnProgress) -> None:
        owner_id = login.principal.actor_id
        steps: dict[Step, StepUpdate] = {}

        def report_step(step: Step, state: StepState) -> None:
            update = StepUpdate(step=step, state=state)
            if steps.get(step) != update:
                record_step(step, state)
                steps[step] = update
                stages.append(update)

        async def run() -> PublishedTurn:
            self.auth.check(login)
            stages.append("input_review")
            reviewed = await self.reviewer.review(
                ReviewRequest(turn.request_id, "input", {"message": message.message}), report_step=report_step,
            )
            if reviewed.approved_content is None:
                return PublishedTurn(
                    status={"unavailable": "unavailable", "revise": "revise"}.get(reviewed.decision, "blocked"),
                    review_reason=reviewed.reason_code,
                )
            self.auth.check(login)
            approved_message = message.model_copy(update={"message": reviewed.approved_content["message"]})
            if (self.intent_enabled or self.demo_enabled) and is_standalone_topic(approved_message.message):
                # A safe bare topic must never pull the previous student's records into this turn.
                context = TurnContext(owner_id, turn.request_id, turn.session_id, 0, SessionState(), [], login.principal)
                candidate = await run_intent_turn(
                    approved_message, context, report_stage=stages.append, report_step=report_step,
                    routing_version=self.config.intent_routing_version,
                )
            elif self.handle_turn is None and not self.intent_enabled:
                candidate = demo_result(approved_message, turn.request_id) if self.demo_enabled else PublishedTurn(
                    status="unavailable",
                )
            else:
                if self.handle_turn is None:
                    manager = self.harness.memory if self.harness else MemoryManager()
                    context = await MemoryService(self.history, manager).context(
                        login, turn, message, approved_message.message,
                    )
                else:
                    snapshot = await run_in_threadpool(self.storage.snapshot, owner_id, turn.session_id)
                    items = await self.history.history_items(owner_id, snapshot.history, turn.request_id)
                    state = snapshot.state
                    if any(item.status == "denied" or (item.status == "unavailable" and old.result.reply)
                           for item, old in zip(items, snapshot.history)):
                        state = SessionState()
                        items = []
                    context = TurnContext(owner_id, turn.request_id, turn.session_id, snapshot.version,
                                          state, items, login.principal)
                self.auth.check(login)
                if self.handle_turn is not None:
                    stages.append("handle_task")
                    candidate = await self.handle_turn(approved_message, context)
                else:
                    candidate = await run_intent_turn(
                        approved_message, context, self.intent_model, self.harness,
                        routing_version=self.config.intent_routing_version,
                        model_first=self.config.intent_model_first, reply_model=self.reply_model,
                        conversation_model=self.conversation_model, notices=self.notices,
                        report_stage=stages.append,
                        report_step=report_step,
                    )
            self.auth.check(login)
            stored_question = approved_message.message
            if self.config.data_source in {"mysql", "yiban"}:
                stored_question = IDENTIFIER.sub("【编号已隐藏】", stored_question)
            result = candidate.model_copy(update={
                "approved_message": stored_question if candidate.approved_message is not None else None,
                "grant_revision": login.principal.revision if self.config.data_source in {"mysql", "yiban"}
                and (candidate.protected_subject_refs or candidate.profile_view) else None,
                "review_reason": None,
            })
            visible = await self.history.visible_result(owner_id, result, turn.request_id)
            if visible.reply is not None:
                stages.append("output_review")
            reviewed_result = await self.review_output(turn, visible, report_step)
            if reviewed_result.session_update and reviewed_result.session_update.intent_snapshot:
                reviewed_result.session_update.intent_snapshot.source_turn_id = turn.request_id
            if reviewed_result.reply and (reviewed_result.protected_subject_refs or reviewed_result.reply.citations
                                          or reviewed_result.memory_sources):
                return await self.history.visible_result(owner_id, reviewed_result, turn.request_id)
            return reviewed_result

        async def run_authorized() -> PublishedTurn:
            if not self.auth.session_enabled:
                return await run()
            # A disconnected browser may still own a running turn. Check even while
            # a model or service is awaiting I/O, and always reap cancelled work.
            task = asyncio.create_task(run())
            try:
                while not task.done():
                    await asyncio.wait({task}, timeout=0.25)
                    self.auth.check(login)
                return task.result()
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        try:
            with measure_turn(turn.request_id) as metrics:
                try:
                    result = await asyncio.wait_for(run_authorized(), timeout=self.config.turn_timeout_seconds)
                    self.auth.check(login)
                except AuthFailure as exc:
                    result = PublishedTurn(status="unavailable" if exc.status == 503 else "denied")
                    steps.clear()
                metrics.status = result.status
        except Exception as exc:
            logger.warning("Chat turn %s failed (%s)", turn.request_id, type(exc).__name__)
            result = PublishedTurn(status="unavailable")
            for update in tuple(steps.values()):
                if update.state == "running":
                    report_step(update.step, "unavailable")
        if result.status != "denied":
            result = result.model_copy(update={"processing_steps": list(steps.values())})
        try:
            await run_in_threadpool(self.storage.finish, turn, result)
        except Exception as exc:
            logger.error("Chat turn %s could not be saved (%s)", turn.request_id, type(exc).__name__)
        finally:
            self.active_stages.pop(turn.request_id, None)
            stages.finish()
