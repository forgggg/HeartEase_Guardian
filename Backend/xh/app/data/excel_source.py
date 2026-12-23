from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from app.data.source import AcademicDataSource, AcademicFacts, StudentCandidate, StudentResolution, TermAcademicFacts
from app.data.terms import normalize_term, term_key

CRITICAL_FILES = {
    "students": "students.xlsx",
    "academic_summary": "academic_summary.xlsx",
    "course_results": "course_results.xlsx",
    "attendance": "attendance.xlsx",
    "credit_progress": "credit_progress.xlsx",
}
OPTIONAL_FILES = {
    "remedial_records": "remedial_records.xlsx",
    "batch_metadata": "batch_metadata.xlsx",
}

ALIASES = {
    "student_id": ("student_id", "学号"),
    "name": ("name", "姓名"),
    "major": ("major", "专业", "专业名称"),
    "grade": ("grade", "年级"),
    "class_name": ("class_name", "班级", "班级名称", "所在班级"),
    "status": ("status", "学籍状态", "学生状态"),
    "term": ("term", "学期", "学年学期"),
    "course_id": ("course_id", "课程编号", "课程号"),
    "course_name": ("course_name", "课程名称", "课程"),
    "course_type": ("course_type", "课程性质", "课程属性"),
    "credits": ("credits", "credit", "学分"),
    "score": ("score", "总成绩", "成绩"),
    "passed": ("passed", "是否通过"),
    "absence_count": ("absence_count", "缺勤次数", "旷课次数"),
    "late_count": ("late_count", "迟到次数"),
    "leave_count": ("leave_count", "请假次数"),
    "earned_credits": ("earned_credits", "所获学分", "已获得总学分"),
    "expected_credits": ("expected_credits", "应获学分"),
    "required_credits": ("required_credits", "毕业要求学分"),
    "record_type": ("type", "类型", "考试性质"),
    "status": ("status", "状态"),
    "attempts": ("attempts", "参加次数", "次数"),
    "data_as_of": ("data_as_of", "统计截止时间", "数据截止时间"),
    "gpa": ("gpa", "平均学分绩点"),
    "rank": ("rank", "排名"),
    "cet4": ("cet4", "CET4", "四级成绩"),
    "cet6": ("cet6", "CET6", "六级成绩"),
    "version": ("version", "数据版本"),
    "source_file": ("source_file", "来源文件名"),
    "generated_at": ("generated_at", "生成时间"),
}


class ExcelAcademicDataSource(AcademicDataSource):
    """Reads one file per table and becomes active only when all critical tables pass."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._tables: dict[str, list[dict[str, Any]]] | None = None
        self._headers: dict[str, set[str]] = {}
        self._by_student: dict[tuple[str, str], list[dict[str, Any]]] | None = None

    @property
    def source_kind(self) -> str:
        return "excel"

    @property
    def source_trust(self) -> int:
        return 1

    def is_available(self) -> bool:
        try:
            self._ensure_loaded()
            return True
        except (FileNotFoundError, ValueError, OSError):
            return False

    def student_ids(self) -> list[str]:
        self._ensure_loaded()
        # A roster read indexes this request's workbook once instead of rescanning it per student/term.
        self._by_student = {}
        for table, rows in self._tables.items():
            for row in rows:
                key = (table, str(row.get("student_id", "")))
                self._by_student.setdefault(key, []).append(row)
        return [str(row["student_id"]) for row in self._tables["students"]]

    def _student_rows(self, table: str, student_id: str) -> list[dict[str, Any]]:
        if self._by_student is not None:
            return self._by_student.get((table, student_id), [])
        return [row for row in self._tables.get(table, []) if str(row.get("student_id", "")) == student_id]

    def resolve_student(self, student_ref: str) -> StudentResolution:
        self._ensure_loaded()
        matches = tuple(
            StudentCandidate(
                student_id=str(row["student_id"]),
                class_name=str(row.get("class_name", "")),
            )
            for row in self._tables["students"]
            if str(row.get("student_id", "")) == student_ref
            or str(row.get("name", "")) == student_ref
        )
        return StudentResolution(candidates=matches)

    def is_authorized(self, counselor_id: str, student_id: str) -> bool:
        # Permission resolution remains at the injected authorization source.
        return False

    def get_facts(self, student_id: str, term: str) -> AcademicFacts | None:
        term = normalize_term(term)
        self._ensure_loaded()
        student = next(
            (r for r in self._tables["students"] if str(r["student_id"]) == student_id),
            None,
        )
        if student is None:
            return None
        history = self._history(student_id)
        selected = next((item for item in history if item.term == term), None)
        if selected is None:
            return self._facts(student, term, None, history)
        return self._facts(student, term, selected, history)

    def get_latest_facts(self, student_id: str) -> AcademicFacts | None:
        self._ensure_loaded()
        student = next(
            (r for r in self._tables["students"] if str(r["student_id"]) == student_id),
            None,
        )
        if student is None:
            return None
        history = self._history(student_id)
        selected = history[0] if history else None
        return self._facts(student, selected.term if selected else "unknown", selected, history)

    def _ensure_loaded(self) -> None:
        if self._tables is not None:
            return
        tables: dict[str, list[dict[str, Any]]] = {}
        for name, filename in CRITICAL_FILES.items():
            path = self.directory / filename
            if not path.exists():
                raise FileNotFoundError(path)
            headers, tables[name] = self._read_table(path)
            self._headers[name] = set(headers)
        self._validate_required_columns(self._headers)
        for name, filename in OPTIONAL_FILES.items():
            path = self.directory / filename
            if path.exists():
                headers, tables[name] = self._read_table(path)
                self._headers[name] = set(headers)
            else:
                tables[name] = []
        self._tables = tables

    def _history(self, student_id: str) -> tuple[TermAcademicFacts, ...]:
        terms = {
            normalize_term(str(row["term"]))
            for table in ("course_results", "attendance", "credit_progress")
            for row in self._student_rows(table, student_id)
            if row.get("term")
        }
        return tuple(
            self._term(student_id, term)
            for term in sorted(terms, key=term_key, reverse=True)
        )

    def _term(self, student_id: str, term: str) -> TermAcademicFacts:
        course_rows = [
            self._course(row)
            for row in self._rows("course_results", student_id, term)
        ]
        attendance_rows = [
            self._attendance(row) for row in self._rows("attendance", student_id, term)
        ]
        credit_row = next(iter(self._rows("credit_progress", student_id, term)), None)
        remedial_rows = self._rows("remedial_records", student_id, term)
        remedial = [
            self._remedial(row)
            for row in remedial_rows
            if row.get("record_type") in {"remedial", "retake"}
        ]
        confirmed_empty = any(
            row.get("record_type") == "no_records" and not row.get("course_id")
            for row in remedial_rows
        )
        rows = [*self._rows("course_results", student_id, term), *self._rows("attendance", student_id, term)]
        if credit_row:
            rows.append(credit_row)
        return TermAcademicFacts(
            term=term,
            courses=course_rows or None,
            attendance=attendance_rows or None,
            credits=(
                {
                    "earned_credits": self._number(credit_row.get("earned_credits")),
                    "expected_credits": self._number(credit_row.get("expected_credits")),
                    "required_credits": self._number(credit_row.get("required_credits")),
                }
                if credit_row
                else None
            ),
            remedial_records=remedial if remedial or confirmed_empty else None,
            as_of=self._as_of(rows),
        )

    def _facts(
        self,
        student: dict[str, Any],
        term: str,
        selected: TermAcademicFacts | None,
        history: tuple[TermAcademicFacts, ...],
    ) -> AcademicFacts:
        missing = []
        if selected is None:
            missing.append("term_academic_data")
        else:
            if not selected.courses:
                missing.append("courses")
            if not selected.attendance or any(row.get("absence_count") is None for row in selected.attendance):
                missing.append("attendance")
            if not selected.credits:
                missing.append("credits")
        current_key = term_key(term)
        known_season = current_key[1] > 0
        scoped_history = tuple(
            item for item in history
            if item.term == term or (
                known_season
                and term_key(item.term)[1] > 0
                and term_key(item.term) < current_key
            )
        )
        previous = next(
            (item.courses for item in scoped_history if item.term != term),
            None,
        ) if selected else None
        return AcademicFacts(
            student={
                "student_id": str(student["student_id"]),
                "name": str(student.get("name", "")),
                "major": str(student.get("major", "")),
                "grade": str(student.get("grade", "")),
                "class_name": str(student.get("class_name", "")),
                "status": str(student.get("status", "")),
            },
            term=term,
            current_courses=selected.courses if selected else None,
            previous_courses=previous,
            attendance=selected.attendance if selected else None,
            credits=selected.credits if selected else None,
            remedial_records=selected.remedial_records if selected else None,
            missing_fields=missing,
            sources=[f"excel:{name}" for name in CRITICAL_FILES] + self._metadata_sources(),
            as_of=selected.as_of if selected else self._file_as_of(),
            history=scoped_history,
            source_kind=self.source_kind,
            source_trust=self.source_trust,
            academic_summary=self._academic_summary(str(student["student_id"]), term),
        )

    def _academic_summary(self, student_id: str, term: str) -> dict[str, Any] | None:
        rows = [
            row
            for row in self._student_rows("academic_summary", student_id)
            if normalize_term(str(row.get("term", term))) == term
        ]
        if not rows:
            return None
        row = rows[0]
        return {
            "gpa": self._number(row.get("gpa")),
            "rank": str(row.get("rank", "")) or None,
            "cet4": int(self._number(row.get("cet4")) or 0),
            "cet6": int(self._number(row.get("cet6")) or 0),
        }

    def _metadata_sources(self) -> list[str]:
        rows = self._tables.get("batch_metadata", [])
        if not rows:
            return []
        row = rows[0]
        return [
            f"manifest:{row.get('source_file', 'unknown')}:version={row.get('version', 'unknown')}"
        ]

    def _rows(self, table: str, student_id: str, term: str) -> list[dict[str, Any]]:
        return [
            row
            for row in self._student_rows(table, student_id)
            if normalize_term(str(row.get("term", ""))) == term
        ]

    @classmethod
    def _read_table(cls, path: Path) -> tuple[list[str], list[dict[str, Any]]]:
        workbook = load_workbook(path, read_only=True, data_only=True)
        sheet = workbook.active
        rows = sheet.iter_rows(values_only=True)
        try:
            raw_headers = next(rows)
        except StopIteration:
            raise ValueError(f"空Excel文件：{path.name}")
        headers = [cls._canonical_header(value) for value in raw_headers]
        result = []
        for values in rows:
            if not any(value is not None for value in values):
                continue
            result.append(
                {header: value for header, value in zip(headers, values) if header}
            )
        workbook.close()
        return headers, result

    @staticmethod
    def _canonical_header(value: Any) -> str:
        text = str(value).strip() if value is not None else ""
        for canonical, aliases in ALIASES.items():
            if text in aliases:
                return canonical
        return text

    @staticmethod
    def _validate_required_columns(headers: dict[str, set[str]]) -> None:
        required = {
            "students": {"student_id", "name"},
            "academic_summary": {"student_id"},
            "course_results": {"student_id", "term", "course_name", "score"},
            "attendance": {"student_id", "term"},
            "credit_progress": {"student_id", "term", "earned_credits"},
        }
        for table, columns in required.items():
            available = headers.get(table, set())
            missing = columns - available
            if missing:
                raise ValueError(f"{table}缺少字段：{sorted(missing)}")

    @staticmethod
    def _number(value: Any) -> float | None:
        if value in (None, ""):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _course(cls, row: dict[str, Any]) -> dict[str, Any]:
        score = cls._number(row.get("score"))
        passed = row.get("passed")
        if passed is None or (isinstance(passed, str) and not passed.strip()):
            passed = score >= 60 if score is not None else None
        elif isinstance(passed, str):
            flag = passed.strip().lower()
            if flag in {"是", "通过", "true", "1", "及格"}:
                passed = True
            elif flag in {"否", "未通过", "不通过", "false", "0", "不及格"}:
                passed = False
            else:
                passed = None
        else:
            passed = bool(passed) if passed in (0, 1) else None
        return {
            "course_id": str(row.get("course_id", "")),
            "course_name": str(row.get("course_name", "")),
            "course_type": str(row.get("course_type", "")),
            "credits": cls._number(row.get("credits")),
            "score": score,
            "passed": passed,
        }

    @classmethod
    def _attendance(cls, row: dict[str, Any]) -> dict[str, Any]:
        counts = {}
        for key in ("absence_count", "late_count", "leave_count"):
            raw = row.get(key)
            value = None if isinstance(raw, bool) else cls._number(raw)
            counts[key] = int(value) if value is not None and value.is_integer() and value >= 0 else None
        return {"course_id": str(row.get("course_id", "")), **counts}

    @classmethod
    def _remedial(cls, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "course_id": str(row.get("course_id", "")),
            "type": str(row.get("record_type", "")),
            "status": str(row.get("status", "")),
            "attempts": int(cls._number(row.get("attempts")) or 0),
        }

    def _as_of(self, rows: list[dict[str, Any]]) -> str:
        values = [str(row["data_as_of"]) for row in rows if row.get("data_as_of")]
        if values:
            return max(values)
        metadata = self._tables.get("batch_metadata", [])
        if metadata and metadata[0].get("data_as_of"):
            return str(metadata[0]["data_as_of"])
        return self._file_as_of()

    def _file_as_of(self) -> str:
        timestamp = max(
            (self.directory / filename).stat().st_mtime
            for filename in CRITICAL_FILES.values()
        )
        return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
