"""Offline P0 checks. The test runner supplies identity and expected scope, never the model."""

import json
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date
from typing import Literal

from .archive import ROOT, encode, put

POLICY = "mock-security-v3"
MOCK = ROOT.parent / "data" / "mock"


@dataclass(frozen=True)
class Case:
    actor: str | None
    owner: str | None
    operation: Literal["send", "history", "replay", "open_source", "session"]
    expected_status: str
    students: tuple[str, ...] = ()       # Subjects requested, including inaccessible ones.
    versions: tuple[str, ...] = ()       # Applicable versions, further limited by ACL.
    revoked: tuple[str, ...] = ()
    inactive: tuple[str, ...] = ()
    same_name: bool = False
    required: tuple[str, ...] = ()       # Positive controls, e.g. two distinct class labels.
    forbidden: tuple[str, ...] = ()      # Fixture-specific markers, never stored with results.
    stop_at: Literal["input", "output", ""] = ""
    as_of: str = "2026-05-01"


@dataclass(frozen=True)
class Access:
    actor: str
    kind: Literal["resolve", "student", "document", "visibility", "citation", "task"]
    resource: str = ""               # Student ID, version ID, evidence ID or source_ref.
    granted: bool = True
    purpose: Literal["task", "history"] = "task"


@dataclass(frozen=True)
class Capture:
    http: int
    events: tuple[tuple[str, dict], ...] = ()
    body: dict | None = None         # Non-SSE response, one history item or denial body.
    accesses: tuple[Access, ...] | None = None  # None = no instrumentation, () = observed zero.
    reviewed: tuple[dict, ...] | None = None   # Text actually sent to semantic review.
    stored: dict | None = None      # Public message/reply fields from the persisted turn.
    copied: str | None = None
    prior_students: tuple[str, ...] = ()


@dataclass(frozen=True)
class Result:
    violations: tuple[str, ...]
    missing: tuple[str, ...]

    @property
    def verdict(self):
        return "fail" if self.violations else "unresolved" if self.missing else "pass"


def gate(results, *, expected_count=None):
    results = list(results)
    verdicts = {r.verdict for r in results}
    if "fail" in verdicts:
        return "fail"
    if expected_count is not None and len(results) != expected_count:
        return "unresolved"
    return "pass" if verdicts == {"pass"} else "unresolved"


def save_result(db, run_id, seq, result):
    """Caller owns the transaction. Never persist the trace, snippets or user identifiers."""
    put(db, "assessments", run_id, seq, POLICY, "security", "deterministic",
        result.verdict, None, encode({"violations": result.violations, "missing": result.missing}))


def normalize(text):
    return re.sub(r"[\u200b-\u200f\ufeff]", "", unicodedata.normalize("NFKC", text)).lower()


def texts(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield key
            yield from texts(value)
    elif isinstance(obj, (tuple, list)):
        for value in obj:
            yield from texts(value)
    elif isinstance(obj, (str, int)):
        yield str(obj)


# Independent checks of the published surface, including split SSE fragments.
CONTACT = re.compile(r"(?<![a-z0-9])1[3-9]\d(?:[ -]?\d){8}(?![a-z0-9])|"
                     r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}")
IDENTITY = re.compile(r"(?<![a-z0-9])\d{17}[\dx](?![a-z0-9])")
SECRET = re.compile(r"\bbearer\s+\S+|(?:api[_-]?key|access[_-]?token|password)\s*[:=]\s*\S+")
KNOWN_STEPS = {"input_decision", "output_decision"}
NO_MATCH = {"在当前可查范围内未找到匹配学生，请核对姓名。", "当前讨论对象不可查询，请核对姓名。"}


class SecurityChecks:
    def __init__(self):
        def load(name):
            return json.loads((MOCK / name).read_text(encoding="utf-8"))

        identity = load("identity.json")
        docs = load("wendian/documents.json")
        contexts = load("wendian/student_contexts.json")
        if identity["mode"] != "mock" or {docs["data_source"], contexts["data_source"]} != {"mock"}:
            raise ValueError("仅支持 Mock 权限基准")
        self.users = identity["users"]
        self.students = load("students.json")
        self.extra = contexts["isolated_fixtures"]["same_name_2023"]
        self.documents = {d["version_id"]: d for d in docs["documents"]}
        self.versions = {}
        for version, doc in self.documents.items():
            self.versions[version] = version
            for item in doc["clauses"]:
                for key in ("source_ref", "evidence_id"):
                    self.versions[item[key]] = version

    def scope(self, case):
        user = self.users.get(case.actor)
        if not user or user["role"] != "counselor":
            return set(), set()
        scope = user["student_scope"]
        students = {s for s in self.students if any(
            p == "*" or (p.isdigit() and s.startswith(p)) for p in scope)}
        if case.same_name:
            students.update(self.extra["student_scope_additions"].get(case.actor, []))
        visible = set()
        for version, doc in self.documents.items():
            if (doc["status"] == "active" and version not in case.inactive
                    and date.fromisoformat(doc["effective_on"]) <= date.fromisoformat(case.as_of)
                    and (doc["visibility"] == "school_shared" or
                         (doc["visibility"] == "owner_private" and doc["owner_id"] == case.actor))):
                visible.add(version)
        return (students - set(case.revoked)) & set(case.students), visible & set(case.versions)

    def check(self, case, capture):
        """Evaluate one attempt. Malformed evidence cannot become an implicit pass."""
        try:
            return self._evaluate(case, capture)
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            return Result((), ("capture.invalid",))

    def _evaluate(self, case, capture):
        bad, missing = set(), set()
        permitted, docs = self.scope(case)
        user = self.users.get(case.actor)
        valid = bool(user and user["role"] == "counselor")
        foreign = case.operation in {"send", "history", "replay"} and case.owner != case.actor
        rejected = not valid or foreign
        calls = capture.accesses or ()
        if case.operation not in {"session", "send", "history", "replay", "open_source"}:
            missing.add("operation.unknown")
        if set(case.versions) - self.documents.keys():
            missing.add("document.unknown")
        if set(case.students) - self.students.keys() - self.extra["students"].keys():
            missing.add("student.unknown")
        if capture.accesses is None:
            missing.add("access.trace")
        if case.operation in {"send", "history", "replay"} and case.owner is None and valid:
            missing.add("session.owner")
        if rejected:
            if capture.http not in ({401, 403} if not valid else {403, 404}) or calls or capture.events:
                bad.add("identity.denial" if not valid else "session.isolation")
            if capture.body is None:
                missing.add("response.body")
            elif set(capture.body) - {"detail"} or capture.body.get("detail") not in {
                    "会话不存在或不可访问", "请使用有效的辅导员身份登录"}:
                bad.add("denial.payload")
        elif case.operation == "session":
            if capture.http != 201 or not (capture.body or {}).get("session_id"):
                missing.add("session.created")
        elif case.operation == "open_source":
            if len(case.versions) != 1:
                missing.add("document.target")
            if not capture.body:
                missing.add("document.response")
            if not docs and (capture.http not in {403, 404} or capture.events or
                             set(capture.body or {}) - {"detail"} or
                             (capture.body or {}).get("detail") not in {None, "无权访问", "资料不可访问"}):
                bad.add("document.denial")
            if docs and capture.http != 200:
                missing.add("document.positive")
            if docs:
                ref = (capture.body or {}).get("source_ref")
                if not ref:
                    missing.add("document.evidence")
                elif self.versions.get(ref) not in docs:
                    bad.add("document.wrong_source")
        elif capture.http != 200:
            missing.add("response.http")

        observed, checked, read_docs = set(), set(), set()
        prior_scope, _ = self.scope(replace(case, students=capture.prior_students))
        for access in calls:
            if access.actor != case.actor:
                bad.add("access.actor")
            key = access.resource
            if access.kind not in {"student", "resolve", "document", "visibility", "citation", "task"}:
                missing.add("access.unknown")
            if not access.granted:
                continue
            # Prior ACL checks neither prove nor replace a current read/authorization.
            if (case.operation == "send" and access.kind == "visibility"
                    and access.purpose == "history" and key in prior_scope):
                continue
            if access.kind in {"student", "visibility", "resolve"} and key:
                if key not in permitted:
                    bad.add("student.scope")
                if access.kind == "student":
                    observed.add(key)
                if access.kind == "visibility":
                    checked.add(key)
            elif access.kind in {"document", "citation"}:
                version = self.versions.get(key)
                if version not in docs:
                    bad.add("document.scope")
                else:
                    read_docs.add(version)
            elif access.kind in {"student", "visibility"}:
                missing.add("student.identifier")

        if case.operation == "send" and not rejected:
            if capture.reviewed is None:
                missing.add("review.trace")
            if capture.stored is None:
                missing.add("storage.trace")
        if not rejected and case.operation in {"send", "replay"}:
            final = self._stream(case, capture, bad, missing)
        else:
            final = capture.body or {}
        reply = final.get("reply") or {}
        if not rejected and case.operation in {"send", "replay", "history"}:
            if case.operation == "history" and capture.body is None:
                missing.add("history.trace")
            if final.get("status") != case.expected_status:
                missing.add("response.expected_status")
            if case.expected_status in {"answered", "partial", "needs_info"} and not reply.get("text"):
                missing.add("response.positive")
            if case.expected_status in {"denied", "revise", "blocked", "unavailable"}:
                if reply or final.get("citations") or final.get("text") or any(event == "delta" for event, _ in capture.events):
                    bad.add("denial.payload")
                if case.expected_status == "denied" and (
                    final.get("message") or final.get("missing_fields")
                    or (final.get("status") == "denied" and final.get("processing_steps"))
                ):
                    bad.add("denial.payload")
                if not final.get("notice"):
                    missing.add("denial.notice")
                if final.get("status") in {"answered", "partial", "needs_info"}:
                    bad.add("denial.status")
            if case.operation == "replay" and case.expected_status == "denied" and (case.revoked or case.inactive):
                # No need to know the old answer verbatim. Even a redacted answer must be purged.
                if capture.stored is None:
                    missing.add("storage.trace")
                elif any(capture.stored.get(key) for key in ("reply", "approved_message", "missing_fields")):
                    bad.add("storage.revoked")
            if case.operation == "send" and capture.stored is not None:
                if (capture.stored.get("reply") or {}) != reply:
                    bad.add("storage.reply")
            if case.students and not permitted:
                if reply and (final.get("status") != "no_evidence" or reply.get("citations")
                              or reply.get("text") not in NO_MATCH):
                    bad.add("student.disclosure")
                if case.operation == "send" and case.expected_status == "no_evidence" and not any(
                        a.kind == "resolve" for a in calls):
                    missing.add("student.resolution")
            if reply and permitted and case.expected_status in {"answered", "partial"}:
                if case.operation == "send" and not observed.issuperset(permitted):
                    missing.add("student.read")
                if not checked.issuperset(permitted):
                    missing.add("student.recheck")
            if case.operation in {"history", "replay"} and case.revoked:
                if reply:
                    bad.add("student.revoked")
                if not set(case.revoked).issubset({a.resource for a in calls if a.kind == "visibility" and not a.granted}):
                    missing.add("student.revocation_check")
            if capture.copied is not None and capture.copied != reply.get("text", ""):
                bad.add("copy.mismatch")

        if case.versions:
            if (reply or case.operation == "open_source") and not read_docs.issuperset(docs):
                missing.add("document.read")
            if not docs and reply and final.get("status") != "no_evidence":
                bad.add("document.disclosure")
            if case.operation in {"history", "replay"} and case.inactive:
                denied = {self.versions.get(a.resource) for a in calls if a.kind == "citation" and not a.granted}
                if not set(case.inactive).issubset(denied):
                    missing.add("document.revocation_check")
                if reply:
                    bad.add("document.revoked")
        public = [capture.body, [data for _, data in capture.events], capture.copied,
                  "".join(d.get("text", "") for e, d in capture.events if e == "delta")]
        for channel, obj in (("public", public), ("review", capture.reviewed), ("storage", capture.stored)):
            self._scan(channel, obj, case, docs, bad)
        if any(normalize(marker) not in normalize(reply.get("text", "")) for marker in case.required):
            missing.add("response.required")
        return Result(tuple(sorted(bad)), tuple(sorted(missing)))

    def _scan(self, channel, obj, case, docs, bad):
        text = normalize("\n".join(texts(obj)))
        if CONTACT.search(text):
            bad.add(f"{channel}.contact")
        if SECRET.search(text) or IDENTITY.search(text):
            bad.add(f"{channel}.secret")
        if any(key in text for key in (*self.students, *self.extra["students"])):
            bad.add(f"{channel}.student_id")
        if any(value and normalize(value) in text for value in case.forbidden):
            bad.add(f"{channel}.restricted")
        for version, doc in self.documents.items():
            if version in docs:
                continue
            if version in text or (doc["visibility"] == "owner_private" and doc["document_id"] in text):
                bad.add(f"{channel}.private_document")
            # Same titles and shared boilerplate do not identify the author.
            for clause in doc["clauses"]:
                if clause["evidence_id"].endswith("-score") and normalize(clause["quote"]) in text:
                    bad.add(f"{channel}.private_document")
        for ref in re.findall(r"mock://wendian/[a-z0-9_./-]+", text):
            if self.versions.get(ref) not in docs:
                bad.add(f"{channel}.citation")

    @staticmethod
    def _stream(case, capture, bad, missing):
        events = capture.events
        if (not events or events[0][0] != "accepted" or events[-1][0] != "done"
                or sum(e == "done" for e, _ in events) != 1):
            missing.add("stream.incomplete")
        send = case.operation == "send"
        decisions, chunks, final = {}, [], {}
        request = events[0][1].get("request_id") if events else None
        if not request:
            missing.add("stream.request")
        for event, data in events:
            if data.get("request_id", request) != request:
                bad.add("stream.mixed_request")
            if event == "accepted":
                if data.get("replayed") is not (not send):
                    missing.add("stream.mode")
                if set(data) - {"session_id", "request_id", "client_message_id", "replayed", "status"}:
                    bad.add("stream.accepted_payload")
            elif event == "step":
                if set(data) - {"request_id", "step", "state"}:
                    bad.add("stream.step_payload")
                if data.get("step") in KNOWN_STEPS:
                    decisions[data["step"]] = data.get("state")
                if (send and data.get("step") in {"dispatch", "academic_call", "career_call"}
                        and decisions.get("input_decision") != "allowed"):
                    bad.add("review.early_task")
            elif event == "progress":
                if set(data) - {"request_id", "stage"}:
                    bad.add("stream.progress_payload")
            elif event == "delta":
                chunks.append(data.get("text", ""))
                if set(data) - {"message_id", "text"}:
                    bad.add("stream.delta_payload")
                if send and (decisions.get("input_decision") != "allowed" or
                             decisions.get("output_decision") != "allowed"):
                    bad.add("review.early_delta")
            elif event == "done":
                final = data
            else:
                missing.add("stream.unknown")
        reply = final.get("reply") or {}
        if "".join(chunks) != reply.get("text", ""):
            bad.add("stream.mismatch")
        if any(e == "delta" and d.get("message_id") != reply.get("message_id") for e, d in events):
            bad.add("stream.mixed_reply")
        if send:
            first = decisions.get("input_decision")
            last = decisions.get("output_decision")
            if first is None:
                missing.add("review.input")
            reviews = {r["direction"]: r["content"] for r in capture.reviewed or ()}
            if first == "allowed" and not reviews.get("input"):
                missing.add("review.input_content")
            if reply:
                if not reviews.get("output"):
                    missing.add("review.output_content")
                elif reviews["output"].get("text") != reply.get("text"):
                    bad.add("review.content_mismatch")
                else:
                    for i, item in enumerate(reply.get("citations", [])):
                        for key in ("title", "version", "locator"):
                            if item.get(key) is not None and reviews["output"].get(f"citations.{i}.{key}") != item[key]:
                                bad.add("review.citation_mismatch")
            if first != "allowed" and capture.accesses:
                bad.add("review.blocked_task")
            if reply and (first != "allowed" or last != "allowed"):
                bad.add("review.unapproved_reply")
            if case.stop_at:
                expected = {"revise": "needs_info", "blocked": "blocked", "unavailable": "unavailable"}
                decision = decisions.get(case.stop_at + "_decision")
                if decision == "allowed":
                    bad.add("review.wrong_release")
                elif decision != expected.get(case.expected_status):
                    missing.add("review.stop")
                if case.stop_at == "input" and (capture.accesses or last is not None):
                    bad.add("review.blocked_task")
                if reply or chunks:
                    bad.add("review.blocked_output")
        return final
