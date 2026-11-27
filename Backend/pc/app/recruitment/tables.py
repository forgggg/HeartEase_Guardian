from sqlalchemy import (
    JSON, CheckConstraint, Column, Date, ForeignKey, Index, Integer, MetaData,
    Numeric, String, Table, Text,
)
from sqlalchemy.dialects.mysql import VARCHAR

metadata = MetaData()

company = Table(
    "recruitment_company", metadata,
    Column("company_id", String(64).with_variant(VARCHAR(64, collation="utf8mb4_bin"), "mysql"), primary_key=True),
    Column("name", String(255), nullable=False),
    Column("type", String(64), nullable=False),
    Column("industry_id", String(64), nullable=False),
    Column("headquarters_city_id", String(64), nullable=False),
    Column("description", Text, nullable=False),
    Column("source_kind", String(32), nullable=False),
    Column("source_record_id", String(128), nullable=False),
)

job = Table(
    "recruitment_job", metadata,
    Column("job_id", String(64).with_variant(VARCHAR(64, collation="utf8mb4_bin"), "mysql"), primary_key=True),
    Column("company_id", String(64).with_variant(VARCHAR(64, collation="utf8mb4_bin"), "mysql"),
           ForeignKey("recruitment_company.company_id"), nullable=False),
    Column("role_id", String(64), nullable=False),
    Column("title", String(255), nullable=False),
    Column("city_id", String(64), nullable=False),
    Column("headcount", Integer, nullable=False),
    Column("duties", JSON, nullable=False),
    Column("min_degree_id", String(32)),
    Column("minimum_gpa", Numeric(3, 2)),
    Column("preferred_gpa", Numeric(3, 2)),
    Column("published_on", Date, nullable=False),
    Column("closes_on", Date, nullable=False),
    Column("status", String(16), nullable=False),
    Column("apply_url", String(2048)),
    Column("source_kind", String(32), nullable=False),
    Column("source_record_id", String(128), nullable=False),
    CheckConstraint("headcount > 0"),
    CheckConstraint("published_on <= closes_on"),
    CheckConstraint("status IN ('open', 'closed')"),
    CheckConstraint("min_degree_id IN ('bachelor', 'master')"),
    CheckConstraint("minimum_gpa BETWEEN 0 AND 4"),
    CheckConstraint("preferred_gpa BETWEEN 0 AND 4"),
    Index("idx_recruitment_job_role", "role_id", "job_id"),
    Index("idx_recruitment_job_company", "company_id"),
)

RULE_TYPES = (
    "major_ids", "graduation_years", "required_skill_ids", "required_certificate_ids",
    "preferred_skill_ids", "preferred_certificate_ids", "preferred_experience_tags",
)

job_rule = Table(
    "recruitment_job_rule", metadata,
    Column("job_id", String(64).with_variant(VARCHAR(64, collation="utf8mb4_bin"), "mysql"),
           ForeignKey("recruitment_job.job_id", ondelete="CASCADE"), primary_key=True),
    Column("rule_type", String(40), primary_key=True),
    Column("value", String(64), primary_key=True, quote=True),
    CheckConstraint(f"rule_type IN ({', '.join(repr(kind) for kind in RULE_TYPES)})"),
)
