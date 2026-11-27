from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import case, func, literal, or_, select, true
from sqlalchemy.engine import Connection

from ..models import StudentMatchProfile
from .models import Company, ConditionKey, Decision, Job, JobMatch
from .tables import company, job, job_rule

MET, UNKNOWN, UNMET = 0, 1, 2
DEGREE_ORDER = {"bachelor": 1, "master": 2}
REQUIREMENTS: dict[ConditionKey, str] = {
    "city_ids": "CITY_NOT_ACCEPTED",
    "graduation_year": "GRADUATION_YEAR_MISMATCH",
    "degree_id": "DEGREE_TOO_LOW",
    "major_id": "MAJOR_MISMATCH",
    "skill_ids": "REQUIRED_SKILL_MISSING",
    "certificate_ids": "REQUIRED_CERTIFICATE_MISSING",
    "gpa": "GPA_TOO_LOW",
}


def _rules_exist(kind: str, *filters):
    return select(1).where(
        job_rule.c.job_id == job.c.job_id, job_rule.c.rule_type == kind, *filters,
    ).correlate(job).exists()


def _one_of(kind: str, value: str | None):
    if value is None:
        return case((_rules_exist(kind), UNKNOWN), else_=MET)
    return case(
        (~_rules_exist(kind), MET),
        (_rules_exist(kind, job_rule.c.value == value), MET),
        else_=UNMET,
    )


def _all_of(kind: str, values: list[str] | None):
    if values is None:
        return case((_rules_exist(kind), UNKNOWN), else_=MET)
    return case((_rules_exist(kind, job_rule.c.value.not_in(values)), UNMET), else_=MET)


def _at_least(requirement, value):
    if value is None:
        return case((requirement.is_not(None), UNKNOWN), else_=MET)
    return case((requirement > value, UNMET), else_=MET)


def _evaluated_jobs(profile: StudentMatchProfile, as_of: date, role_ids: list[str]):
    preferences = profile.preferences
    cities = preferences.city_ids if preferences and preferences.city_restriction else None
    degree_rank = case(DEGREE_ORDER, value=job.c.min_degree_id)
    gpa = Decimal(str(profile.gpa)) if profile.gpa is not None else None
    year = profile.graduation_year
    checks = {
        "city_ids": case((job.c.city_id.not_in(cities), UNMET), else_=MET) if cities else literal(MET),
        "graduation_year": _one_of("graduation_years", str(year) if year is not None else None),
        "degree_id": _at_least(degree_rank, DEGREE_ORDER.get(profile.degree_id)),
        "major_id": _one_of("major_ids", profile.major_id),
        "skill_ids": _all_of("required_skill_ids", profile.skill_ids),
        "certificate_ids": _all_of("required_certificate_ids", profile.certificate_ids),
        "gpa": _at_least(job.c.minimum_gpa, gpa),
    }
    availability = case(
        (job.c.status != "open", "JOB_CLOSED"),
        (job.c.published_on > as_of, "NOT_YET_PUBLISHED"),
        (job.c.closes_on < as_of, "JOB_EXPIRED"),
    )
    checked = select(
        job.c.job_id, job.c.company_id, availability.label("availability"),
        *(check.label(name) for name, check in checks.items()),
    )
    if role_ids:
        checked = checked.where(job.c.role_id.in_(role_ids))
    checked = checked.cte("checked_jobs")
    decision = case(
        (or_(checked.c.availability.is_not(None), *(checked.c[key] == UNMET for key in checks)), "ineligible"),
        (or_(*(checked.c[key] == UNKNOWN for key in checks)), "needs_confirmation"),
        else_="eligible",
    )
    return select(checked, decision.label("decision")).cte("classified_jobs")


def _match_statement(profile: StudentMatchProfile, as_of: date, role_ids: list[str],
                     status: Decision, limit: int, offset: int):
    classified = _evaluated_jobs(profile, as_of, role_ids)
    eligible = classified.c.decision == "eligible"
    pending = classified.c.decision == "needs_confirmation"
    totals = select(
        func.count(func.distinct(case((eligible, classified.c.company_id)))).label("company_count"),
        func.count(case((eligible, 1))).label("job_count"),
        func.count(case((pending, 1))).label("pending_job_count"),
        func.count(case((classified.c.decision == "ineligible", 1))).label("ineligible_job_count"),
    ).cte("match_totals")
    page = select(classified).where(classified.c.decision == status).order_by(
        classified.c.job_id,
    ).limit(limit).offset(offset).cte("match_page")

    # 汇总行始终存在，页码超出范围时也能返回完整计数。
    return select(
        totals, page,
        *job.c,
        *(column.label(f"company_{column.name}") for column in company.c),
    ).select_from(
        totals.outerjoin(page, true())
        .outerjoin(job, job.c.job_id == page.c.job_id)
        .outerjoin(company, company.c.company_id == page.c.company_id)
    ).order_by(page.c.job_id)


def _page_rules(conn: Connection, job_ids: list[str]) -> dict[str, dict[str, list[str]]]:
    if not job_ids:
        return {}
    by_job = defaultdict(lambda: defaultdict(list))
    rows = conn.execute(
        select(job_rule).where(job_rule.c.job_id.in_(job_ids))
        .order_by(job_rule.c.job_id, job_rule.c.rule_type, job_rule.c.value)
    )
    for row in rows:
        by_job[row.job_id][row.rule_type].append(row.value)
    return by_job


def _make_job_match(row, rules: dict[str, list[str]], profile: StudentMatchProfile) -> JobMatch:
    requirements = {
        "major_ids": rules.get("major_ids", []),
        "min_degree_id": row[job.c.min_degree_id],
        "required_skill_ids": rules.get("required_skill_ids", []),
        "required_certificate_ids": rules.get("required_certificate_ids", []),
        "minimum_gpa": row[job.c.minimum_gpa],
    }
    vacancy = Job.model_validate({
        **{column.name: row[column] for column in job.c if column.name not in {
            "min_degree_id", "minimum_gpa", "preferred_gpa", "source_kind", "source_record_id",
        }},
        "requirements": requirements,
        "preferences": {
            "preferred_skill_ids": rules.get("preferred_skill_ids", []),
            "preferred_certificate_ids": rules.get("preferred_certificate_ids", []),
            "preferred_experience_tags": rules.get("preferred_experience_tags", []),
            "preferred_gpa": row[job.c.preferred_gpa],
        },
        "graduation_years": [int(year) for year in rules.get("graduation_years", [])],
        "source": {"kind": row[job.c.source_kind], "record_id": row[job.c.source_record_id]},
    })
    employer = Company.model_validate({
        **{column.name: row[f"company_{column.name}"] for column in company.c
           if column.name not in {"source_kind", "source_record_id"}},
        "source": {"kind": row["company_source_kind"], "record_id": row["company_source_record_id"]},
    })
    applicable = {
        "city_ids": bool(profile.preferences and profile.preferences.city_restriction and profile.preferences.city_ids),
        "graduation_year": bool(vacancy.graduation_years),
        "degree_id": vacancy.requirements.min_degree_id is not None,
        "major_id": bool(vacancy.requirements.major_ids),
        "skill_ids": bool(vacancy.requirements.required_skill_ids),
        "certificate_ids": bool(vacancy.requirements.required_certificate_ids),
        "gpa": vacancy.requirements.minimum_gpa is not None,
    }
    expired = row["availability"]
    return JobMatch(
        job=vacancy,
        company=employer,
        decision=row["decision"],
        matched_conditions=[key for key in REQUIREMENTS if applicable[key] and row[key] == MET] if not expired else [],
        missing_fields=[key for key in REQUIREMENTS if row[key] == UNKNOWN] if not expired else [],
        excluded_reasons=[expired] if expired else [
            reason for key, reason in REQUIREMENTS.items() if row[key] == UNMET
        ],
    )


def fetch_matches(conn: Connection, profile: StudentMatchProfile, as_of: date,
                  role_ids: list[str], status: Decision, limit: int, offset: int):
    statement = _match_statement(profile, as_of, role_ids, status, limit, offset)
    rows = conn.execute(statement).mappings().all()
    keys = ("company_count", "job_count", "pending_job_count", "ineligible_job_count")
    counts = {key: rows[0][key] for key in keys}
    page = [row for row in rows if row[job.c.job_id] is not None]
    rules = _page_rules(conn, [row[job.c.job_id] for row in page])
    items = [_make_job_match(row, rules.get(row[job.c.job_id], {}), profile) for row in page]
    return counts, items
