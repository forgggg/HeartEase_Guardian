from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, PlainSerializer, StringConstraints, model_validator

CatalogId = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")]
RecordId = Annotated[str, StringConstraints(min_length=1, max_length=64)]
Gpa = Annotated[Decimal, Field(ge=0, le=4, decimal_places=2), PlainSerializer(float, when_used="json")]
GraduationYear = Annotated[int, Field(ge=1900, le=2200)]
DegreeId = Literal["bachelor", "master"]
Decision = Literal["eligible", "needs_confirmation", "ineligible"]
ConditionKey = Literal[
    "city_ids", "graduation_year", "degree_id", "major_id", "skill_ids",
    "certificate_ids", "gpa",
]


class RecruitmentSource(BaseModel):
    kind: str = Field(min_length=1, max_length=32)
    record_id: str = Field(min_length=1, max_length=128)


class Company(BaseModel):
    company_id: RecordId
    name: str = Field(min_length=1, max_length=255)
    type: str = Field(max_length=64)
    industry_id: CatalogId
    headquarters_city_id: CatalogId
    description: str
    source: RecruitmentSource


class JobRequirements(BaseModel):
    major_ids: list[CatalogId]
    min_degree_id: DegreeId | None
    required_skill_ids: list[CatalogId]
    required_certificate_ids: list[CatalogId]
    minimum_gpa: Gpa | None


class JobPreferences(BaseModel):
    preferred_skill_ids: list[CatalogId]
    preferred_certificate_ids: list[CatalogId]
    preferred_experience_tags: list[CatalogId]
    preferred_gpa: Gpa | None


class Job(BaseModel):
    job_id: RecordId
    company_id: RecordId
    role_id: CatalogId
    title: str = Field(min_length=1, max_length=255)
    city_id: CatalogId
    headcount: int = Field(gt=0)
    duties: list[str]
    graduation_years: list[GraduationYear]
    requirements: JobRequirements
    preferences: JobPreferences
    published_on: date
    closes_on: date
    status: Literal["open", "closed"]
    apply_url: str | None = Field(max_length=2048)
    source: RecruitmentSource

    @model_validator(mode="after")
    def check_dates(self) -> Job:
        if self.published_on > self.closes_on:
            raise ValueError("发布日期必须早于或等于截止日期")
        return self


class JobMatch(BaseModel):
    job: Job
    company: Company
    decision: Decision
    matched_conditions: list[ConditionKey]
    missing_fields: list[ConditionKey]
    excluded_reasons: list[str]


class RecruitmentMatches(BaseModel):
    student_id: str
    as_of: date
    data_source: Literal["mock", "mysql"]
    student_dataset_version: str | None
    company_count: int = Field(description="所有符合条件岗位去重后的企业数")
    job_count: int = Field(description="分页前符合条件的岗位数")
    pending_job_count: int
    ineligible_job_count: int
    status: Decision
    total: int = Field(description="当前状态筛选下的岗位总数")
    limit: int
    offset: int
    items: list[JobMatch]
