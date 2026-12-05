from pydantic import BaseModel

from .responses import Analysis, Recommendation, RegulationResult


class WendianRequest(BaseModel):
    request_id: str
    domain: str = "academic"
    query: str
    student_facts: dict


class WendianResponse(BaseModel):
    status: str
    regulations: list[RegulationResult]


class FenghuoRequest(BaseModel):
    request_id: str
    is_analysis: bool = False
    student_id: str | None = None
    term: str | None = None
    facts: dict


class LLMResult(BaseModel):
    analysis: Analysis
    recommendations: list[Recommendation]
