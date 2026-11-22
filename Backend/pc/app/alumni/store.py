"""鹏程模块1 · 历届学生信息查询：内存知识库（mock 阶段）。

本次新增文件。初期开发按本地 mock 进行（AGENTS.md 约定）：
- 启动时从 data/mock/alumni.json 播种；
- 增删改只在进程内生效，重启后恢复为 mock 种子数据；
- 后续接入真实历届去向库时，替换为与 app/resume/store.py 相同的
  json / mysql 存储门面，函数签名保持不变。
"""

from __future__ import annotations

import threading

from ..util import now
from .data import load
from .models import AlumniPatch, AlumniProfile, Destination

_lock = threading.Lock()
_items: dict[str, AlumniProfile] | None = None


def _ensure() -> dict[str, AlumniProfile]:
    global _items
    if _items is None:
        with _lock:
            if _items is None:
                _items = {a.id: a for a in load()}
    return _items


def reset() -> None:
    """测试/演示用：丢弃进程内改动，回到 mock 种子数据。"""
    global _items
    with _lock:
        _items = None


def all_items() -> list[AlumniProfile]:
    """按毕业年份倒序、学号倒序排列。"""
    return sorted(
        _ensure().values(), key=lambda a: (a.grad_year, a.id), reverse=True
    )


def get(alumni_id: str) -> AlumniProfile | None:
    return _ensure().get(alumni_id)


def search(
    q: str = "",
    destination_type: str = "",
    major: str = "",
    city: str = "",
    tag: str = "",
    grad_year: str = "",
    limit: int = 20,
    offset: int = 0,
) -> tuple[int, list[AlumniProfile]]:
    """多条件检索：关键词命中姓名/学号/专业/去向单位/岗位/标签/院校。"""
    items = all_items()

    def hit_destination(a: AlumniProfile) -> bool:
        return any(
            q in d.organization or q in d.position or q in d.city or q in d.type
            for d in a.destinations
        )

    out = []
    for a in items:
        if q and not (
            q in a.id
            or q in a.name
            or q in a.major
            or q in a.college
            or q in a.city
            or any(q in t for t in a.tags)
            or hit_destination(a)
        ):
            continue
        if destination_type and not any(
            d.type == destination_type for d in a.destinations
        ):
            continue
        if major and major not in a.major:
            continue
        if city and city not in (a.city or "") and not any(
            city in d.city for d in a.destinations
        ):
            continue
        if tag and not any(tag in t for t in a.tags):
            continue
        if grad_year and a.grad_year != grad_year:
            continue
        out.append(a)

    return len(out), out[offset : offset + limit]


def create(profile: AlumniProfile) -> None:
    items = _ensure()
    if profile.id in items:
        raise ValueError(f"学号已存在：{profile.id}")
    with _lock:
        items[profile.id] = profile


def update(alumni_id: str, patch: AlumniPatch, actor: str) -> AlumniProfile:
    items = _ensure()
    target = items.get(alumni_id)
    if target is None:
        raise KeyError(alumni_id)

    for field, value in patch.model_dump(exclude_unset=True).items():
        if field == "destinations" and value is not None:
            value = [Destination(**d.model_dump()) for d in value]
        setattr(target, field, value)
    target.updated_by = actor
    target.updated_at = now()
    return target


def delete(alumni_id: str) -> bool:
    items = _ensure()
    with _lock:
        return items.pop(alumni_id, None) is not None
