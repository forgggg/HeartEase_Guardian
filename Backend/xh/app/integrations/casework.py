"""Importable from the repository root or the academic service, without a new server."""
from collections.abc import Mapping
from typing import Protocol

import httpx


class DecisionProvider(Protocol):
    """Future upstream decision port. None means unavailable, never a miss."""
    async def evaluate(self, *, request_id: str, student_id: str, term: str,
                       evidence: dict) -> dict | None: ...


async def career_profile(client: httpx.AsyncClient, *, student_id: str, request_id: str,
                         counselor_id: str) -> dict | None:
    """Use a service-authenticated PC client. A profile is context only."""
    try:
        response = await client.post("/internal/v1/career/profile", json=dict(
            counselor_id=counselor_id, request_id=request_id, student_id=student_id))
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict) and data.get("student_id") == student_id:
            return {k: data[k] for k in ("student_id", "profile_as_of", "progress") if k in data}
    except (httpx.HTTPError, ValueError):
        return None
    return None


def plan_evidence(major_id: str, cohort: int, program_type: str):
    from Backend.wendian.plans import find_plan
    try:
        plan = find_plan(major_id, cohort, program_type)
    except (ValueError, KeyError, OSError, TypeError):
        return None
    if not plan:
        return None
    return dict(version=plan.version, minimum=plan.minimum, required=plan.required,
                evidence_refs=[item.source_ref for item in plan.clauses])


def make_record_reader(client: httpx.AsyncClient, counselor_map: Mapping[str, str]):
    """Optional hook for the existing Changfeng create_app(record_reader=...) parameter."""
    from Backend.changfeng.harness import RecordBatch

    async def read(task, owner_id, request_id):
        actor = counselor_map.get(owner_id)
        if not actor:
            raise PermissionError
        fields = task.known_fields
        if task.intent not in ("warning_lookup", "todo_lookup"):
            return None
        response = await client.post("/internal/v1/academic/work-records", json=dict(
            counselor_id=actor, request_id=request_id, intent=task.intent,
            student_ref=task.subject_ref.removeprefix("xh:") if task.subject_ref else fields.get("student_name"),
            time_range=fields.get("time_range"), todo_status=fields.get("todo_status")))
        if response.status_code in (401, 403, 404):
            raise PermissionError
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except ValueError:
            return None
        if not isinstance(data, dict) or data.get("request_id") != request_id or data.get("counselor_id") != actor:
            raise PermissionError
        if not isinstance(data.get("text"), str) or not isinstance(data.get("subject_refs"), list):
            return None
        return RecordBatch(owner_id, task.id, data["text"], tuple(data["subject_refs"]))
    return read
