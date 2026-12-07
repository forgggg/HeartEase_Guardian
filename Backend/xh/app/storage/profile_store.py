from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path

from app.schemas.agent_outputs import AcademicProfile, AcademicProfileHistorySummary

_LOCK = threading.RLock()


class JsonAcademicProfileStore:
    """Stores one current profile per student and append-only reduced history."""

    def __init__(self, var_dir: Path) -> None:
        self.current_path = var_dir / "academic_profiles.json"
        self.history_path = var_dir / "academic_profile_history.json"

    def save(self, profile: AcademicProfile) -> AcademicProfile:
        student_id = profile.student.student_id
        with _LOCK:
            current = self._read_current()
            existing_raw = current.get(student_id)
            if existing_raw:
                existing = AcademicProfile.model_validate(existing_raw)
                if existing.source_fingerprint == profile.source_fingerprint:
                    return existing
                if profile.source_trust < existing.source_trust:
                    return existing
                self._append_history(self._summary(existing))
            current[student_id] = profile.model_dump(mode="json")
            self._atomic_write(self.current_path, current)
            return profile

    def get(self, student_id: str) -> AcademicProfile | None:
        with _LOCK:
            raw = self._read_current().get(student_id)
            return AcademicProfile.model_validate(raw) if raw else None

    def history(self, student_id: str) -> list[AcademicProfileHistorySummary]:
        with _LOCK:
            rows = self._read_json(self.history_path, [])
            return [AcademicProfileHistorySummary.model_validate(row) for row in rows if row["student_id"] == student_id]

    def _read_current(self) -> dict:
        return self._read_json(self.current_path, {})

    def _append_history(self, summary: AcademicProfileHistorySummary) -> None:
        rows = self._read_json(self.history_path, [])
        rows.append(summary.model_dump(mode="json"))
        self._atomic_write(self.history_path, rows)

    @staticmethod
    def _summary(profile: AcademicProfile) -> AcademicProfileHistorySummary:
        return AcademicProfileHistorySummary(
            student_id=profile.student.student_id,
            term=profile.term,
            indicators=profile.indicators,
            trends=profile.trends,
            completeness_status=profile.completeness_status,
            source_kind=profile.source_kind,
            source_trust=profile.source_trust,
            source_fingerprint=profile.source_fingerprint,
            profile_version=profile.profile_version,
            generated_at=profile.generated_at,
            archived_at=datetime.now(timezone.utc),
        )

    @staticmethod
    def _read_json(path: Path, default):
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _atomic_write(path: Path, value) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
