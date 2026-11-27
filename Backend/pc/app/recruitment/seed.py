from __future__ import annotations

from pathlib import Path

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import delete, insert, select, update
from sqlalchemy.engine import Connection

from .models import Company, Job
from .tables import company, job, job_rule


class RecruitmentSeedError(ValueError):
    pass


def read_mock_records(root: Path) -> tuple[list[Company], list[Job]]:
    try:
        companies = TypeAdapter(list[Company]).validate_json((root / "companies.json").read_bytes())
        jobs = TypeAdapter(list[Job]).validate_json((root / "jobs.json").read_bytes())
    except (OSError, ValidationError) as exc:
        raise RecruitmentSeedError(f"无法读取招聘样例：{exc}") from exc
    company_ids = {item.company_id for item in companies}
    if len(company_ids) != len(companies) or len({item.job_id for item in jobs}) != len(jobs):
        raise RecruitmentSeedError("招聘样例中的企业或岗位 ID 重复")
    if missing := {item.company_id for item in jobs} - company_ids:
        raise RecruitmentSeedError(f"招聘岗位引用了未定义企业：{sorted(missing)}")
    if any(item.source.kind != "synthetic" for item in [*companies, *jobs]):
        raise RecruitmentSeedError("招聘样例的来源必须标记为 synthetic")
    return companies, jobs


def _flatten_source(record: dict) -> dict:
    source = record.pop("source")
    return {**record, "source_kind": source["kind"], "source_record_id": source["record_id"]}


def _write_mock_rows(conn: Connection, table, key, rows: list[dict]) -> None:
    if not rows:
        return
    keys = [row[key.name] for row in rows]
    existing = conn.execute(
        select(key, table.c.source_kind).where(key.in_(keys)).with_for_update()
    )
    originals = {identifier: kind for identifier, kind in existing}
    if conflicts := [identifier for identifier, kind in originals.items() if kind != "synthetic"]:
        raise RecruitmentSeedError(f"{table.name} 的 ID 与实际招聘数据冲突：{sorted(conflicts)}")

    new_rows = [row for row in rows if row[key.name] not in originals]
    if new_rows:
        conn.execute(insert(table), new_rows)
    for row in rows:
        identifier = row[key.name]
        if identifier in originals:
            values = {name: value for name, value in row.items() if name != key.name}
            conn.execute(update(table).where(key == identifier).values(**values))


def import_mock_records(conn: Connection, companies: list[Company], jobs: list[Job]) -> None:
    """在调用方事务中导入样例，更新同 ID 的演示记录和条件。"""
    _write_mock_rows(conn, company, company.c.company_id, [
        _flatten_source(item.model_dump()) for item in companies
    ])
    job_rows, rules = [], []
    for item in jobs:
        row = _flatten_source(item.model_dump(exclude={"requirements", "preferences", "graduation_years"}))
        row.update(
            min_degree_id=item.requirements.min_degree_id,
            minimum_gpa=item.requirements.minimum_gpa,
            preferred_gpa=item.preferences.preferred_gpa,
        )
        job_rows.append(row)
        values = {
            "major_ids": item.requirements.major_ids,
            "graduation_years": item.graduation_years,
            "required_skill_ids": item.requirements.required_skill_ids,
            "required_certificate_ids": item.requirements.required_certificate_ids,
            "preferred_skill_ids": item.preferences.preferred_skill_ids,
            "preferred_certificate_ids": item.preferences.preferred_certificate_ids,
            "preferred_experience_tags": item.preferences.preferred_experience_tags,
        }
        for kind, identifiers in values.items():
            if len(identifiers) != len(set(identifiers)):
                raise RecruitmentSeedError(f"{item.job_id} 的 {kind} 存在重复值")
            rules.extend(
                {"job_id": item.job_id, "rule_type": kind, "value": str(identifier)}
                for identifier in identifiers
            )
    _write_mock_rows(conn, job, job.c.job_id, job_rows)
    if jobs:
        conn.execute(delete(job_rule).where(job_rule.c.job_id.in_([item.job_id for item in jobs])))
    if rules:
        conn.execute(insert(job_rule), rules)
