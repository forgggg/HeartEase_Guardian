"""Server-side sessions for an isolated test login or a trusted campus verifier."""

import hashlib
import hmac
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
)

from .config import Settings, read_policy_json

# Domain privileges (e.g. reviewing a warning) are still checked by the owning service.
ROLE_MAP = {
    "student_affairs_counselor": "counselor",
    "counselor": "counselor",
    "auditor": "auditor",
    "student": "student",
    "admin": "admin",
    "career": "career",
}


class AuthFailure(Exception):
    def __init__(self, status: int):
        self.status = status
        self.detail = {
            401: "登录凭据无效或已过期，请重新登录。",
            403: "当前账号没有辅导员工作台权限。",
            503: "暂时无法核实登录身份，请稍后重试。",
        }[status]
        super().__init__(self.detail)


@dataclass(frozen=True)
class Principal:
    actor_id: str
    name: str
    organization: str
    role: str
    revision: int
    student_scope: frozenset[str] | None = field(default_factory=frozenset, repr=False)
    permissions: frozenset[str] = field(default_factory=frozenset)
    # A login can expire on credential rotation without revoking historical grants.
    login_revision: int = field(default=0, repr=False)

    def allows_student(self, student_id: str) -> bool:
        # Only the isolated dev_token test adapter delegates scope entirely to the service.
        return self.role == "counselor" and (self.student_scope is None or student_id in self.student_scope)

    def permits(self, operation: str) -> bool:
        return self.role == "counselor" and operation in self.permissions


class IdentitySource(Protocol):
    def lookup(self, actor_id: str) -> Principal | None: ...


class _Account(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1)
    organization: str = Field(min_length=1)
    role: str
    student_scope: list[str] = Field(default_factory=list)
    permissions: list[Literal["contact.read", "profile.support", "risk.screen"]] = Field(default_factory=list)
    active: StrictBool
    revision: StrictInt = Field(ge=1)

    @field_validator("student_scope")
    @classmethod
    def exact_ids(cls, value: list[str]) -> list[str]:
        if any(not sid or "*" in sid for sid in value):
            raise ValueError("学生范围须逐项指定")
        return value

    @field_validator("role")
    @classmethod
    def known_role(cls, value: str) -> str:
        if value not in ROLE_MAP:
            raise ValueError("未知岗位")
        return value


class _Directory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["mock"]
    users: dict[str, _Account]


class MockIdentitySource:
    """Read a small local directory afresh. Never reuse stale grants on a read error."""

    def __init__(self, path: Path):
        self.path = path

    def read_directory(self) -> _Directory:
        data = read_policy_json(self.path)
        return _Directory.model_validate(data)

    def lookup(self, actor_id: str) -> Principal | None:
        user = self.read_directory().users.get(actor_id)
        if not user or not user.active:
            return None
        return Principal(actor_id, user.name, user.organization, ROLE_MAP[user.role], user.revision,
                         frozenset(user.student_scope), frozenset(user.permissions))


@dataclass(frozen=True)
class Login:
    principal: Principal
    key: bytes = field(repr=False)
    expires_at: float


def _key(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


class Authentication:
    """Session state is owned by the app event loop. No bearer goes into the business context."""

    def __init__(
        self, settings: Settings, source: IdentitySource, clock: Callable[[], float] = time.time,
    ):
        self.verify_credential: Callable[[str], str | None] | None = None
        self.settings = settings
        self.source = source
        self.clock = clock
        self._sessions: dict[bytes, Login] = {}

    @property
    def mock_enabled(self) -> bool:
        return self.settings.env == "dev" and self.settings.auth_mode == "mock"

    @property
    def campus_enabled(self) -> bool:
        return (self.settings.env == "prod" and self.settings.auth_mode == "campus"
                and self.settings.data_source == "mysql" and self.verify_credential is not None)

    @property
    def directory_enabled(self) -> bool:
        return (self.settings.env == "dev" and self.settings.data_source == "yiban"
                and self.settings.auth_mode == "yiban_test" and self.verify_credential is not None)

    @property
    def session_enabled(self) -> bool:
        return self.mock_enabled or self.campus_enabled or self.directory_enabled

    def _configured_user(self, credential: str) -> str:
        if self.campus_enabled or self.directory_enabled:
            try:
                actor = self.verify_credential(credential)
            except Exception:
                raise AuthFailure(503) from None
            if not actor or actor not in self.settings.campus_actors:
                raise AuthFailure(401)
            return actor
        if self.settings.env != "dev" or not credential.strip():
            raise AuthFailure(401)
        raw = credential.encode()
        if any(hmac.compare_digest(raw, key.get_secret_value().encode())
               for key in (self.settings.academic_harness_token, self.settings.career_harness_token)):
            raise AuthFailure(401)
        matches = [
            account for account, secret in self.settings.dev_tokens.items()
            if hmac.compare_digest(raw, secret.get_secret_value().encode())
        ]
        if len(matches) != 1 or not matches[0].strip():
            raise AuthFailure(401)
        return matches[0]

    def _current(self, actor_id: str) -> Principal:
        try:
            current = self.source.lookup(actor_id)
        except Exception:
            raise AuthFailure(503) from None
        if current is not None and current.actor_id != actor_id:
            raise AuthFailure(503)
        # A changed account invalidates every old session, even after a later reactivation.
        for key, login in tuple(self._sessions.items()):
            if login.principal.actor_id == actor_id and current != login.principal:
                del self._sessions[key]
        if current is None:
            raise AuthFailure(401)
        return current

    def login(self, credential: str) -> tuple[str, Login]:
        if not self.session_enabled:
            raise AuthFailure(401)
        user = self._current(self._configured_user(credential))
        now = self.clock()
        for key, old in tuple(self._sessions.items()):
            if old.expires_at <= now:
                del self._sessions[key]
        # Bound memory per test account without evicting another counselor's login.
        existing = [k for k, item in self._sessions.items() if item.principal.actor_id == user.actor_id]
        if len(existing) >= 32:
            del self._sessions[existing[0]]
        token = secrets.token_urlsafe(32)
        login = Login(user, _key(token), now + self.settings.login_ttl_seconds)
        self._sessions[login.key] = login
        return token, login

    def logout(self, token: str) -> None:
        self._sessions.pop(_key(token), None)

    def resolve(self, token: str) -> Login:
        if self.settings.env != "dev" and not self.campus_enabled:
            raise AuthFailure(401)
        if self.settings.auth_mode == "dev_token":
            actor = self._configured_user(token)
            return Login(self.authority(actor), b"", float("inf"))
        login = self._sessions.get(_key(token))
        if login is None:
            raise AuthFailure(401)
        self.check(login, counselor=False)
        return login

    def check(self, login: Login, *, counselor: bool = True) -> None:
        if self.settings.env != "dev" and not self.campus_enabled:
            raise AuthFailure(401)
        if self.session_enabled:
            if self._sessions.get(login.key) is not login or self.clock() >= login.expires_at:
                self._sessions.pop(login.key, None)
                raise AuthFailure(401)
            if self._current(login.principal.actor_id) != login.principal:
                raise AuthFailure(401)
        if counselor and login.principal.role != "counselor":
            raise AuthFailure(403)

    def authority(self, actor_id: str) -> Principal:
        """Re-read the server grant, including for work outside a browser session."""
        if self.campus_enabled or self.directory_enabled:
            if actor_id not in self.settings.campus_actors:
                raise AuthFailure(401)
        elif self.settings.env != "dev" or actor_id not in self.settings.dev_tokens:
            raise AuthFailure(401)
        if self.session_enabled:
            current = self._current(actor_id)
            if current.role != "counselor":
                raise AuthFailure(403)
            return current
        if self.settings.auth_mode != "dev_token":
            raise AuthFailure(401)
        return Principal(actor_id, actor_id, "isolated-test", "counselor", 0, None,
                         frozenset({"contact.read", "profile.support", "risk.screen"}))

    def can_scan(self, actor_id: str) -> bool:
        try:
            return self.authority(actor_id).permits("risk.screen")
        except AuthFailure:
            return False
