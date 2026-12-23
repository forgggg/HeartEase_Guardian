"""Shared authentication dependencies and the development login API."""

from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .identity import Authentication, AuthFailure, Login

bearer = HTTPBearer(auto_error=False)
PRIVATE = {"Cache-Control": "private, no-store"}


async def credential(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> str:
    if (credentials is None or not credentials.credentials.strip()
            or len(request.headers.getlist("authorization")) != 1):
        raise AuthFailure(401)
    return credentials.credentials


Bearer = Annotated[str, Depends(credential)]


async def authenticated(request: Request, token: Bearer) -> Login:
    return request.app.state.auth.resolve(token)


async def get_counselor(login: Annotated[Login, Depends(authenticated)]) -> Login:
    if login.principal.role != "counselor":
        raise AuthFailure(403)
    return login


def register_auth(app: FastAPI, auth: Authentication) -> None:
    app.state.auth = auth

    @app.exception_handler(AuthFailure)
    async def on_failure(_: Request, error: AuthFailure) -> JSONResponse:
        headers = dict(PRIVATE)
        headers["X-Auth-Status"] = "failed"
        if error.status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        # The chat API's denial contract allows only a fixed, non-identifying detail.
        detail = "请使用有效的辅导员身份登录" if error.status == 401 else error.detail
        return JSONResponse({"detail": detail}, status_code=error.status, headers=headers)

    if not auth.session_enabled:
        return

    router = APIRouter(prefix="/v1/auth", tags=["身份认证"])

    def describe(session: Login) -> dict:
        actor = session.principal
        return {
            "user": {"id": actor.actor_id, "name": actor.name,
                     "organization": actor.organization, "role": actor.role,
                     "roles": [actor.role], "permissions": sorted(actor.permissions) if actor.role == "counselor" else []},
            "expires_at": session.expires_at,
        }

    @router.post("/login")
    async def login(token: Bearer) -> JSONResponse:
        access_token, session = auth.login(token)
        return JSONResponse({
            **describe(session), "access_token": access_token, "token_type": "Bearer",
            "expires_in": auth.settings.login_ttl_seconds,
        }, headers=PRIVATE)

    @router.get("/me")
    async def me(session: Annotated[Login, Depends(authenticated)]) -> JSONResponse:
        return JSONResponse(describe(session), headers=PRIVATE)

    @router.post("/logout", status_code=204)
    async def logout(token: Bearer) -> Response:
        # Always allow the caller to discard its bearer, even during a directory outage.
        auth.logout(token)
        return Response(status_code=204, headers=PRIVATE)

    app.include_router(router)
