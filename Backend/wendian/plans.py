"""Select an active school plan from the development catalog. No private uploads."""

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ..xh.app.domain.fenghuo_policy import CATALOG, Clause, effective, verified_sections


MAJORS = {"080901": "计算机科学与技术", "080902": "软件工程"}


@dataclass(frozen=True)
class Plan:
    title: str
    version: str
    minimum: int
    required: int
    clauses: tuple[Clause, ...]


def find_plan(major_id: str, cohort: int, program_type: str, *, path: Path = CATALOG,
              today: date | None = None) -> Plan | None:
    catalog = json.loads(path.read_text(encoding="utf-8"))
    if catalog["data_source"] != "mock":
        raise ValueError("培养方案目录来源错误")
    today = today or date.today()
    scope = dict(major_id=major_id, cohort=cohort, program_type=program_type)
    matches = [
        d for d in catalog["documents"]
        if d["topic"] == "graduation_requirements"
        and d.get("applicability") == scope and effective(d, today)
    ]
    if len(matches) != 1:
        return None

    document = matches[0]
    version = document["version_id"]
    sections = verified_sections(document, path)
    if set(sections) != {"scope", "credits", "completion"}:
        return None
    major = MAJORS.get(major_id)
    if (not major or program_type != "undergraduate"
            or not re.fullmatch(rf"mock-{'cs' if major_id == '080901' else 'se'}-plan-{cohort}-v[1-9]\d*", version)
            or document["title"] != f"{major}专业本科培养方案（{cohort} 级）"
            or sections["scope"].quote != f"本方案适用于 {cohort} 级{major}专业本科生。"):
        return None
    values = re.fullmatch(r"学生须累计修满至少 (\d+) 学分，其中必修课程不少于 (\d+) 学分。", sections["credits"].quote)
    if not values or not 0 < int(values[2]) <= int(values[1]):
        return None
    return Plan(document["title"], version, int(values[1]), int(values[2]),
                (sections["credits"], sections["completion"]))
