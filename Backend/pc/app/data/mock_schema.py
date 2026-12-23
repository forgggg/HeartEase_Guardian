from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..models import StudentExperience, StudentPreferences


class MockCourse(BaseModel):
    name: str
    score: float
    credit: float = 0.0


class AcademicEntry(BaseModel):
    gpa: float
    rank: str
    cet4: int = 0
    cet6: int = 0
    courses: list[MockCourse] = []


class ExperienceItem(BaseModel):
    title: str
    org: str = ""
    start: str = ""
    end: str = ""
    tags: list[str] = []
    bullets: list[str] = []


class ExperienceFile(BaseModel):
    projects: list[ExperienceItem] = []
    internships: list[ExperienceItem] = []


class ProfilePools(BaseModel):
    courses: list[str] = []
    skills: list[str] = []
    certificates: list[str] = []
    awards: list[str] = []


class TemplateDef(BaseModel):
    id: str
    name: str
    sections: list[str]


class JdFile(BaseModel):
    version: int
    roles: dict[str, list[str]]


class RuleDef(BaseModel):
    id: str
    name: str
    severity: Literal["high", "medium", "low"]
    rewritable: bool


class Thresholds(BaseModel):
    min_bullet_chars: int = 10
    max_bullet_chars: int = 60
    min_preserve_ratio: float = 0.35
    keyword_coverage_warn: float = 0.5


class RulesFile(BaseModel):
    version: int
    thresholds: Thresholds
    rules: list[RuleDef]


class MockStudent(BaseModel):
    id: str
    name: str
    gender: str = ""
    major: str = ""
    degree: str = ""
    school: str = ""
    college: str = ""
    class_name: str = ""
    hometown: str = ""
    major_direction: str = ""
    job_category: str = ""
    phone: str = ""
    email: str = ""
    enroll_year: str = ""
    grad_year: str = ""


class MockUser(BaseModel):
    id: str
    name: str
    # 模块1新增：career = 就业指导中心（维护历届学生/招聘信息）
    role: Literal["counselor", "student", "admin", "career"]
    student_scope: list[str] = []


class IdentityFile(BaseModel):
    mode: str = "mock"
    default_user: str
    users: dict[str, MockUser]


class FixedExperiences(BaseModel):
    skill_ids: list[str] | None
    certificate_ids: list[str] | None
    projects: list[StudentExperience]
    internships: list[StudentExperience]
    awards: list[str]


class CatalogItem(BaseModel):
    name: str
    aliases: list[str] = []


class CareerTaxonomy(BaseModel):
    roles: dict[str, CatalogItem]
    skills: dict[str, CatalogItem]
    certificates: dict[str, CatalogItem]
    cities: dict[str, CatalogItem]
    experience_tags: dict[str, CatalogItem]
    majors: dict[str, CatalogItem]
    degrees: dict[str, CatalogItem]
    industries: dict[str, CatalogItem]

    def major_id(self, name: str) -> str | None:
        return self._find_id(name, self.majors)

    def degree_id(self, name: str) -> str | None:
        return self._find_id(name, self.degrees)

    @staticmethod
    def _find_id(name: str, catalog: dict[str, CatalogItem]) -> str | None:
        name = name.strip().casefold()
        for key, item in catalog.items():
            if name == key.casefold() or any(
                name == label.strip().casefold() for label in (item.name, *item.aliases)
            ):
                return key
        return None


class MockPreferences(StudentPreferences):
    @model_validator(mode="after")
    def check_city_restriction(self) -> MockPreferences:
        if self.city_restriction and not self.city_ids:
            raise ValueError("限定城市时须提供至少一个城市")
        return self


class FixedProfileData(BaseModel):
    experiences: dict[str, FixedExperiences]
    preferences: dict[str, MockPreferences]
    taxonomy: CareerTaxonomy
    dataset_version: str | None = None
    as_of: date | None = None


class ProgramProgress(BaseModel):
    plan: str
    earned: int = Field(ge=0)
    minimum: int = Field(gt=0)
    thesis: str
    review: str


class CounselorSupplement(BaseModel):
    """Optional, synthetic counselor data. Never merge this into resume or matching inputs."""
    model_config = ConfigDict(extra="forbid")

    as_of: date
    enrollment: dict[str, str]
    progress: ProgramProgress
    campus: dict[str, str]
    recognition: dict[str, str]
    job_search: dict[str, str]
    support: dict[str, str]


class MockBundle(BaseModel):
    students: dict[str, MockStudent]
    counselor_profiles: dict[str, CounselorSupplement] = Field(default_factory=dict)
    academic: dict[str, AcademicEntry]
    experiences: ExperienceFile
    pools: ProfilePools
    templates: dict[str, TemplateDef]
    jd: JdFile
    rules: RulesFile
    identity: IdentityFile
    manifest: dict = {}
    fixed_profiles: FixedProfileData | None = None
