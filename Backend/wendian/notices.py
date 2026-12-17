"""Read-only school notice lookup for the development application."""
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

CATALOG = Path(__file__).resolve().parents[2] / "data/mock/wendian/documents.json"


@dataclass(frozen=True)
class Notice:
    version: str
    title: str
    source_ref: str
    locator: str
    published_on: date
    quote: str


class MockNotices:
    def __init__(self, counselors, *, path: Path = CATALOG, as_of: date | None = None):
        self.counselors = frozenset(counselors)
        self.path = path
        self.as_of = as_of

    def _published(self, actor: str) -> list[Notice]:
        if actor not in self.counselors:
            raise PermissionError("无通知查询权限")
        content = json.loads(self.path.read_text(encoding="utf-8"))
        if content.get("data_source") != "mock" or not isinstance(content.get("documents"), list):
            raise ValueError("模拟通知目录不可用")
        today = self.as_of or date.today()
        notices = []
        for document in content["documents"]:
            if (document["topic"] != "school_notice" or document["visibility"] != "school_shared"
                    or document["status"] != "active" or document["owner_id"] is not None
                    or document.get("applicability")):
                continue
            published = date.fromisoformat(document["published_on"])
            if (max(published, date.fromisoformat(document["effective_on"])) > today
                    or (document.get("expires_on") and date.fromisoformat(document["expires_on"]) < today)):
                continue
            if not document["clauses"]:
                raise ValueError("通知缺少可核实的原文")
            for clause in document["clauses"]:
                version = document["version_id"]
                if not clause["source_ref"].startswith(f"mock://wendian/{version}/"):
                    raise ValueError("通知来源与版本不一致")
                notices.append(Notice(version, document["title"], clause["source_ref"],
                                      clause["locator"], published, clause["quote"]))
        return notices

    def search(self, actor: str, topic: str) -> Notice | None:
        if not topic.strip():
            raise ValueError("需要查询主题")
        matches = [item for item in self._published(actor) if topic in item.title or topic in item.quote]
        return max(matches, key=lambda item: item.published_on, default=None)

    def visible(self, actor: str, citations) -> bool:
        # Publication, ownership and scope can change between lookup, display and replay.
        visible = {(n.version, n.source_ref, n.title, n.locator) for n in self._published(actor)}
        return all((c.version, c.source_ref, c.title, c.locator) in visible for c in citations)
