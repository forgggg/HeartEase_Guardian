"""Pinned mock policy shared by the standalone academic service and the chat domain."""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

CATALOG = Path(__file__).resolve().parents[4] / "data/mock/wendian/documents.json"
VERSION = "mock-fenghuo-v1"
TITLE = "学业风险研判办法（联调样例）"
DEMO_VERSION = "integration-demo-v1"
DROP_POINTS = 10
# A new wording or threshold needs an explicit rule revision. Never interpret arbitrary text.
ARTICLES = {
    "failed": ("第一条 未通过门数", "本学期未通过课程达到 2 门，触发高等级学业预警。"),
    "absence": ("第二条 考勤", "本学期累计缺勤达到 5 次，触发高等级学业预警。"),
    "single": ("第三条 课程未通过", "本学期有课程未通过，至少提示中风险。"),
    "required": ("第四条 必修课", "本学期有明确标记为必修的课程未通过，提示高风险。"),
    "streak": ("第五条 连续挂科", "截至所查学期，连续至少两个相邻学期各有课程未通过，提示高风险。"),
    "trend": ("第六条 均分下降", f"相邻学期课程均分下降至少 {DROP_POINTS} 分，或三个相邻学期均分逐次下降，提示中风险。"),
    "gap": ("第七条 毕业缺口", "按适用培养方案核算累计总学分和必修学分，缺口不相加。学分不足或有必修课未完成，至少提示中风险。"),
    "window": ("第八条 补修排期", "必修课未开课、未报名且已过截止日，或开报、考核、成绩认定晚于毕业审核日，提示高风险。截止日当天有效。"),
    "grade": ("第九条 学期等级", "已发布预警条件与学期研判取较高等级。无命中且资料完整时提示低风险，缺项时待核实。"),
    "combined": ("第十条 综合研判", "仅在学期与毕业资料完整、截止日一致且均有明确等级时合并，取较高等级。过期排期仅提示更新。"),
}
DEMO_RULES = {
    "failed_course_count": ("failed", 2, "FH_DEMO_001"),
    "absence_count": ("absence", 5, "FH_DEMO_002"),
}


@dataclass(frozen=True)
class Clause:
    source_ref: str
    locator: str
    quote: str


def verified_sections(document: dict, path: Path) -> dict[str, Clause]:
    version = document["version_id"]
    root = (path.parent / "原文").resolve()
    source = (path.parent / document["source_path"]).resolve()
    if source.parent != root or source.suffix != ".md":
        return {}
    body = source.read_text(encoding="utf-8")
    if (not body.startswith("# " + document["title"] + "\n")
            or f"样例版本 `{version}`，生效日期 {document['effective_on']}。" not in body):
        return {}
    sections = {}
    blocks = body.split("\n## ")[1:]
    for item in document["clauses"]:
        key = item["source_ref"].rsplit("/", 1)[-1]
        block = f"{item['locator']}\n\n{item['quote']}"
        if (key in sections or item["source_ref"] != f"mock://wendian/{version}/{key}"
                or item["evidence_id"] != f"{version}-{key}"
                or not blocks or blocks.pop(0).rstrip() != block):
            return {}
        sections[key] = Clause(item["source_ref"], item["locator"], item["quote"])
    return {} if blocks else sections


def effective(doc: dict, today: date) -> bool:
    return (doc["visibility"] == "school_shared" and doc["owner_id"] is None and doc["status"] == "active"
            and max(date.fromisoformat(doc["published_on"]), date.fromisoformat(doc["effective_on"])) <= today
            and (not doc.get("expires_on") or today <= date.fromisoformat(doc["expires_on"])))


def risk_policy(path: Path | None = None, *, today: date | None = None) -> dict[str, Clause]:
    """An empty result disables grading. A missing or ambiguous source never supplies defaults."""
    path = path or CATALOG
    try:
        catalog = json.loads(path.read_text(encoding="utf-8"))
        matches = [d for d in catalog["documents"] if d["topic"] == "academic_risk"
                   and effective(d, today or date.today())]
        if catalog["data_source"] != "mock" or len(matches) != 1:
            return {}
        doc = matches[0]
        if (doc["title"] != TITLE or doc["version_id"] != VERSION
                or doc["applicability"] != {"scope": "mock_academic"}):
            return {}
        sections = verified_sections(doc, path)
        if {k: (s.locator, s.quote) for k, s in sections.items()} != ARTICLES:
            return {}
        return sections
    except (KeyError, TypeError, OSError, ValueError, AttributeError):
        return {}
