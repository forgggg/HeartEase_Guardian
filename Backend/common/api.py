"""HTTP boundary for the chat page, session API, and counselor inbox."""

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from ..changfeng.alerts import AlertCenter
from ..changfeng.harness import ServiceUnavailable
from .auth import get_counselor
from .config import ROOT
from .identity import Authentication, Login
from .models import ChatHistory, SendMessage, SessionCreated
from .store import ChatStore, MessageConflict, SessionBusy, SessionNotFound

Submit = Callable[[Login, str, SendMessage], Awaitable[tuple[str, AsyncIterator[str]]]]
ReadHistory = Callable[[Login, str], Awaitable[ChatHistory]]
Counselor = Annotated[Login, Depends(get_counselor)]


def register_api(
    app: FastAPI,
    *,
    auth: Authentication,
    storage: ChatStore,
    alerts: AlertCenter | None,
    submit: Submit,
    history: ReadHistory,
) -> None:
    router = APIRouter(prefix="/v1/chat", tags=["长风会话"])

    @app.get("/", include_in_schema=False)
    async def preview() -> Response:
        page = ROOT / "Frontend" / "changfeng.html"
        if auth.directory_enabled or auth.mock_enabled:
            html = await run_in_threadpool(page.read_text, encoding="utf-8")
            # The public preview token belongs to the mock page only.
            mode = 'data-directory="yiban"' if auth.directory_enabled else 'data-preview-token="xaut"'
            return HTMLResponse(html.replace('<html lang="zh-CN">', f'<html lang="zh-CN" {mode}>', 1),
                                headers={"Cache-Control": "no-store"})
        return FileResponse(page)

    @app.exception_handler(RequestValidationError)
    async def bad_input(_request: Request, _error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "请求格式不正确"}, status_code=422)

    async def inbox(owner: Login, *, refresh: bool = False, acknowledge: str | None = None,
                    summary: bool = False) -> JSONResponse:
        if not owner.principal.permits("risk.screen"):
            raise HTTPException(403, "当前账号没有批量筛查权限")
        if not alerts:
            raise HTTPException(503, "烽火提醒暂未接入")
        try:
            data = await alerts.inbox(
                owner.principal.actor_id, refresh=refresh, acknowledge=acknowledge,
                check_access=lambda: auth.check(owner),
            )
            auth.check(owner)
        except PermissionError:
            raise HTTPException(403, "当前账号无权查看提醒") from None
        except LookupError:
            raise HTTPException(404, "提醒已更新或不可见") from None
        except ServiceUnavailable:
            raise HTTPException(503, "本次未能核实筛查结果，请重新筛查") from None
        if summary:
            data = {"unread": data["unread"], "checked_at": data["checked_at"]}
        return JSONResponse(data, headers={"Cache-Control": "private, no-store"})

    @router.get("/alerts")
    async def get_alerts(owner: Counselor) -> JSONResponse:
        return await inbox(owner)

    @router.get("/alerts/summary")
    async def count_alerts(owner: Counselor) -> JSONResponse:
        return await inbox(owner, summary=True)

    @router.post("/alerts/refresh")
    async def refresh_alerts(owner: Counselor) -> JSONResponse:
        return await inbox(owner, refresh=True)

    @router.post("/alerts/{event_id}/read")
    async def read_alert(event_id: str, owner: Counselor) -> JSONResponse:
        return await inbox(owner, acknowledge=event_id)

    @router.post("/sessions", response_model=SessionCreated, status_code=201)
    async def create_session(login: Counselor) -> SessionCreated:
        session_id = await run_in_threadpool(storage.create_session, login.principal.actor_id)
        auth.check(login)
        return SessionCreated(session_id=session_id, version=0)

    @router.post(
        "/sessions/{session_id}/messages",
        response_class=StreamingResponse,
        responses={
            200: {"description": "accepted、progress、step、delta 和 done 事件", "content": {
                "text/event-stream": {"schema": {"type": "string"}},
            }},
            401: {"description": "身份验证失败"},
            404: {"description": "会话不存在或不可访问"},
            409: {"description": "消息标识冲突或同一会话已有正在处理的消息"},
        },
    )
    async def send_message(
        session_id: str,
        message: SendMessage,
        login: Counselor,
    ) -> StreamingResponse:
        try:
            request_id, events = await submit(login, session_id, message)
        except SessionNotFound:
            raise HTTPException(404, "会话不存在或不可访问") from None
        except MessageConflict:
            raise HTTPException(409, "消息标识已用于不同内容") from None
        except SessionBusy:
            raise HTTPException(409, "该会话已有一条正在处理的消息") from None

        return StreamingResponse(
            events,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
                "X-Request-ID": request_id,
            },
        )

    @router.get("/sessions/{session_id}/messages", response_model=ChatHistory, response_model_exclude_none=True)
    async def get_history(
        session_id: str, response: Response, login: Counselor,
    ) -> ChatHistory:
        response.headers["Cache-Control"] = "private, no-store"
        try:
            result = await history(login, session_id)
            auth.check(login)
            return result
        except SessionNotFound:
            raise HTTPException(404, "会话不存在或不可访问") from None

    app.include_router(router)
