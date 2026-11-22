"""鹏程模块1 · 历届学生信息查询：mock 知识库加载与校验。

本次新增文件。alumni.json 由本模块独立校验（不复用 mock_store，
避免改动既有模块2的 MockBundle）：坏文件在启动时（app/main.py lifespan）
或首次访问时直接报错，不静默降级 —— 与既有约定一致。
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path

from pydantic import ValidationError

from ..config import settings
from .models import AlumniProfile

logger = logging.getLogger(__name__)


class AlumniDataError(RuntimeError):
    pass


def load_file(path: Path) -> list[AlumniProfile]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise AlumniDataError(f"缺少 mock 文件：{path}")
    except json.JSONDecodeError as exc:
        raise AlumniDataError(f"mock 文件不是合法 JSON：{path}（{exc}）")

    items = raw.get("alumni") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise AlumniDataError(f'{path} 应为 {{"alumni": [...]}} 结构')

    out: list[AlumniProfile] = []
    seen: set[str] = set()
    for item in items:
        try:
            profile = AlumniProfile.model_validate(item)
        except ValidationError as exc:
            raise AlumniDataError(f"{path} 条目校验失败：{item}\n{exc}")
        if profile.id in seen:
            raise AlumniDataError(f"{path} 学号重复：{profile.id}")
        seen.add(profile.id)
        out.append(profile)

    if not out:
        raise AlumniDataError(f"{path} 的 alumni 列表为空")
    return out


@lru_cache
def load() -> list[AlumniProfile]:
    path = Path(settings().mock_dir) / "alumni.json"
    profiles = load_file(path)
    logger.info("alumni mock 知识库已加载：%d 条", len(profiles))
    return profiles
