"""data/mock/*.json 的加载与校验：坏文件在启动/首次访问时直接报错，不静默降级。"""

from __future__ import annotations

import json
import logging
from collections.abc import Set
from functools import lru_cache
from pathlib import Path

from pydantic import ValidationError

from ..config import settings
from .mock_schema import (
    AcademicEntry,
    CareerTaxonomy,
    CounselorSupplement,
    ExperienceFile,
    FixedExperiences,
    FixedProfileData,
    IdentityFile,
    JdFile,
    MockBundle,
    MockPreferences,
    MockStudent,
    ProfilePools,
    RulesFile,
    TemplateDef,
)

logger = logging.getLogger(__name__)


class MockDataError(RuntimeError):
    pass


def _read_raw(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise MockDataError(f"缺少 mock 文件：{path}")
    except json.JSONDecodeError as exc:
        raise MockDataError(f"mock 文件不是合法 JSON：{path}（{exc}）")


def _read(path: Path, model):
    try:
        return model.model_validate(_read_raw(path))
    except ValidationError as exc:
        raise MockDataError(f"mock 文件校验失败：{path}\n{exc}")


def _read_map(path: Path, model) -> dict:
    raw = _read_raw(path)
    if not isinstance(raw, dict):
        raise MockDataError(f"{path} 应为对象（键 → 数据）")
    out = {}
    for key, value in raw.items():
        try:
            out[key] = model.model_validate(value)
        except ValidationError as exc:
            raise MockDataError(f"{path} 键 {key} 校验失败\n{exc}")
    return out


def _read_fixed_profiles(root: Path, manifest: dict) -> FixedProfileData | None:
    filenames = ("student_experiences.json", "preferences.json", "taxonomy.json")
    version = manifest.get("version")
    if not (isinstance(version, int) and version >= 2) and not any(
        (root / name).exists() for name in filenames
    ):
        return None
    try:
        return FixedProfileData(
            experiences=_read_map(root / filenames[0], FixedExperiences),
            preferences=_read_map(root / filenames[1], MockPreferences),
            taxonomy=_read(root / filenames[2], CareerTaxonomy),
            dataset_version=manifest.get("dataset_version"),
            as_of=manifest.get("data_as_of"),
        )
    except ValidationError as exc:
        raise MockDataError(f"{root}/manifest.json 画像版本或日期无效：{exc}") from exc


@lru_cache
def load() -> MockBundle:
    root = Path(settings().mock_dir)
    manifest = _read_raw(root / "manifest.json")
    if not isinstance(manifest, dict):
        raise MockDataError(f"{root}/manifest.json 应为对象")

    supplements = root / "counselor_profiles.json"
    bundle = MockBundle(
        students=_read_map(root / "students.json", MockStudent),
        counselor_profiles=_read_map(supplements, CounselorSupplement) if supplements.exists() else {},
        academic=_read_map(root / "academic.json", AcademicEntry),
        experiences=_read(root / "experiences.json", ExperienceFile),
        pools=_read(root / "profile_pools.json", ProfilePools),
        templates=_read_map(root / "templates.json", TemplateDef),
        jd=_read(root / "jd_keywords.json", JdFile),
        rules=_read(root / "rules.json", RulesFile),
        identity=_read(root / "identity.json", IdentityFile),
        manifest=manifest,
        fixed_profiles=_read_fixed_profiles(root, manifest),
    )

    _cross_check(bundle, root)
    return bundle


def _cross_check(bundle: MockBundle, root: Path) -> None:
    if bundle.counselor_profiles.keys() - bundle.students.keys():
        raise MockDataError(f"{root}/counselor_profiles.json 含未定义学号")
    if bundle.fixed_profiles and any(
        item.as_of != bundle.fixed_profiles.as_of for item in bundle.counselor_profiles.values()
    ):
        raise MockDataError(f"{root}/counselor_profiles.json 与画像批次日期不一致")

    unknown = set(bundle.academic) - set(bundle.students)
    if unknown:
        raise MockDataError(f"{root}/academic.json 含未定义学号：{sorted(unknown)[:5]}")

    missing = set(bundle.students) - set(bundle.academic)
    if missing:
        logger.warning("以下学号无冻结学业数据：%s", sorted(missing)[:5])

    if bundle.fixed_profiles is not None:
        _check_fixed_profiles(bundle.fixed_profiles, bundle.students.keys(), root)

    if not bundle.templates:
        raise MockDataError(f"{root}/templates.json 为空")

    if bundle.identity.default_user not in bundle.identity.users:
        raise MockDataError(
            f"{root}/identity.json 的 default_user 不存在：{bundle.identity.default_user}"
        )

    declared = bundle.manifest.get("students")
    if isinstance(declared, int) and declared != len(bundle.students):
        logger.warning(
            "manifest.students=%s 与 students.json 条数 %s 不一致",
            declared,
            len(bundle.students),
        )


def _check_fixed_profiles(data: FixedProfileData, student_ids: Set[str], root: Path) -> None:
    def check_ids(context: str, ids: list[str] | None, catalog: dict) -> None:
        if ids is None:
            return
        unknown = set(ids) - catalog.keys()
        if unknown or len(ids) != len(set(ids)):
            raise MockDataError(f"{root}/{context} 含无效或重复的 ID：{ids}")

    for filename, records in (
        ("student_experiences.json", data.experiences),
        ("preferences.json", data.preferences),
    ):
        if unknown := records.keys() - student_ids:
            raise MockDataError(f"{root}/{filename} 含未定义学号：{sorted(unknown)}")

    catalog = data.taxonomy
    for sid, row in data.experiences.items():
        context = f"student_experiences.json:{sid}"
        check_ids(context, row.skill_ids, catalog.skills)
        check_ids(context, row.certificate_ids, catalog.certificates)
        for item in [*row.projects, *row.internships]:
            check_ids(context, item.skill_ids, catalog.skills)
            check_ids(context, item.tags, catalog.experience_tags)
    for sid, row in data.preferences.items():
        context = f"preferences.json:{sid}"
        check_ids(context, row.role_ids, catalog.roles)
        check_ids(context, row.city_ids, catalog.cities)
        check_ids(context, row.industry_ids, catalog.industries)
