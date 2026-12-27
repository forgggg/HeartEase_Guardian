from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field, model_validator


def canonical_term(value):
    if not isinstance(value, str):
        raise ValueError("请提供学期代码")
    year, _, season = value.strip().lower().partition("-")
    season = {"1": "spring", "2": "autumn"}.get(season, season)
    return f"{year}-{season}"


AcademicTerm = Annotated[str, Field(pattern=r"^[0-9]{4}-(spring|autumn)$"), BeforeValidator(canonical_term)]


class StudentScope(BaseModel):
    type: Literal["single", "batch"] = "single"
    student_ids: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_mvp_scope(self):
        if self.type != "single" or len(self.student_ids) != 1:
            raise ValueError("第一阶段仅支持单个学生")
        return self


class AnalyzeOptions(BaseModel):
    query_regulations: bool = True
    run_warning_detection: bool = Field(default=True, deprecated=True, description="兼容旧请求，单学生查询始终执行预警判定")
    max_suggestions: int = Field(default=3, ge=1, le=3)


class AcademicAnalyzeRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=100)
    counselor_id: str = Field(min_length=1, max_length=100)
    student_scope: StudentScope
    term: AcademicTerm
    task_type: Literal["academic_risk_analysis"]
    requirement: str = Field(min_length=1, max_length=1000)
    focus: list[Literal["grades", "attendance", "credits"]] = Field(min_length=1)
    options: AnalyzeOptions = Field(default_factory=AnalyzeOptions)


class AcademicProfileRequest(BaseModel):
    counselor_id: str = Field(min_length=1, max_length=100)
    student_ref: str = Field(min_length=1, max_length=100)
