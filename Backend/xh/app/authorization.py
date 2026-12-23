from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol


class StudentAuthorization(Protocol):
    def is_authorized(self, counselor_id: str, student_id: str) -> bool: ...


class MockIdentityAuthorization:
    """Authorize counselors using exact IDs, ID prefixes, or the all-students marker."""

    def __init__(self, identity_file: Path) -> None:
        self.identity_file = identity_file

    def is_authorized(self, counselor_id: str, student_id: str) -> bool:
        if not self.identity_file.exists():
            return False
        data = json.loads(self.identity_file.read_text(encoding="utf-8"))
        user = data.get("users", {}).get(counselor_id)
        if not user or user.get("role") != "counselor" or user.get("active", True) is not True:
            return False
        scopes = user.get("student_scope") or []
        if not student_id or not isinstance(scopes, list):
            return False
        return any(isinstance(scope, str) and scope and (
            scope == "*" or scope == student_id
            or (len(scope) < 12 and scope.isdigit() and len(student_id) == 12 and student_id.isdigit()
                and student_id.startswith(scope))
        ) for scope in scopes)


class AnyStudentAuthorization:
    def __init__(self, *policies: StudentAuthorization) -> None:
        self.policies = policies

    def is_authorized(self, counselor_id: str, student_id: str) -> bool:
        return any(policy.is_authorized(counselor_id, student_id) for policy in self.policies)
