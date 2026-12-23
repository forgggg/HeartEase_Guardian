"""Development authentication boundary for warning data and control operations."""

import hmac
import json
import re
import sqlite3
from typing import Annotated

from fastapi import Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool

from app.config import Settings, settings
from app.errors import AppError
from app.storage.fenghuo_audit import Event

BEARER = HTTPBearer(auto_error=False)
PERMISSIONS = {
    "counselor": {"read"},
    "admin": {"rules"},
    "auditor": {"audit"},
}


class AuditedRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        if self.path == "/health" or (self.path.startswith("/internal/") and self.name not in {"screen", "fenghuo"}):
            return handler

        async def audited(request: Request):
            try:
                response = await handler(request)
            except AppError as exc:
                await finish(request, exc.code)
                raise
            except RequestValidationError as exc:
                await finish(request, "INVALID_REQUEST")
                # Default validation responses can echo a note or an identity supplied by the client.
                raise AppError(422, "INVALID_REQUEST", "请核对请求参数") from exc
            except Exception as exc:
                await finish(request, "SERVICE_ERROR")
                raise AppError(503, "FENGHUO_UNAVAILABLE", "服务暂不可用") from exc
            event = await finish(request, "ok")
            if event:
                response.headers["X-Request-Id"] = event.request_id
                response.headers["Cache-Control"] = "private, no-store"
            return response

        return audited


async def finish(request: Request, outcome: str) -> Event | None:
    event = getattr(request.state, "audit", None)
    if event and not event.committed:
        try:
            await run_in_threadpool(event.record, outcome)
        except (OSError, sqlite3.Error) as exc:
            raise AppError(503, "AUDIT_UNAVAILABLE", "审计服务暂不可用") from exc
    return event


def begin(request: Request, current: Settings) -> Event:
    event = Event(current.var_dir, request.scope["route"].name,
                  target=request.path_params.get("record_id") or request.path_params.get("draft_id"))
    request.state.audit = event
    return event


def grants_for(current: Settings, uid: str) -> tuple[str, bool]:
    identity = json.loads(current.fenghuo_mock_identity_file.read_text(encoding="utf-8"))
    user = identity.get("users", {}).get(uid, {})
    if (identity.get("mode") != "mock" or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", uid)
            or user.get("active", True) is not True or user.get("role") not in PERMISSIONS):
        raise AppError(403, "ACCESS_DENIED", "当前账号不可用")
    grants = user.get("permissions", [])
    if not isinstance(grants, list) or any(item != "warning.review" for item in grants):
        raise AppError(403, "ACCESS_DENIED", "当前账号授权无效")
    return user["role"], user["role"] == "counselor" and "warning.review" in grants


def authenticated(request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(BEARER)],
                  current: Settings = Depends(settings)) -> Event:
    event = begin(request, current)
    if current.app_env != "dev":
        raise AppError(404, "NOT_FOUND", "接口不可用")
    supplied = credentials.credentials.encode() if credentials else b""
    matches = [uid for uid, token in current.fenghuo_access_tokens.items()
               if supplied and hmac.compare_digest(token.get_secret_value().encode(), supplied)]
    if (len(request.headers.getlist("authorization")) != 1 or len(matches) != 1
            or hmac.compare_digest(supplied, current.academic_harness_token.get_secret_value().encode())):
        raise AppError(401, "AUTH_REQUIRED", "请使用有效的个人身份凭据")
    uid = matches[0]
    event.actor = uid
    event.role, event.can_review = grants_for(current, uid)
    if "X-User-Id" in request.headers or "counselor_id" in request.query_params:
        raise AppError(403, "IDENTITY_OVERRIDE", "请勿在请求中指定身份")
    return event


def require(permission: str):
    def check(event: Event = Depends(authenticated)) -> Event:
        if permission not in PERMISSIONS[event.role] and not (permission == "review" and event.can_review):
            raise AppError(403, "ACCESS_DENIED", "当前账号无此操作权限")
        return event
    return check


Reader = Annotated[Event, Depends(require("read"))]
ReviewCounselor = Annotated[Event, Depends(require("review"))]
Administrator = Annotated[Event, Depends(require("rules"))]
Auditor = Annotated[Event, Depends(require("audit"))]
