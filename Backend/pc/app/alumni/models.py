"""鹏程模块1 · 历届学生信息查询：数据模型。

本次新增文件（与既有模块2的 app/models.py 互不覆盖）：
- 历届学生知识库 = 就业 / 实习 / 升学去向 + 经历标签（需求文档 4.1、6.数据需求）；
- Experience/Bullet 直接复用 app.models，保证模块间模型可以相互调用。

后续接入真实历届去向库时，模型字段即数据契约，无需改接口。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..models import Experience

DestinationType = Literal["就业", "升学", "实习"]


class Destination(BaseModel):
    """一条去向记录：就业（公司+岗位）、升学（院校+专业）、实习。"""

    type: DestinationType
    organization: str = ""
    position: str = ""
    city: str = ""
    start: str = ""
    end: str = ""


class AlumniBrief(BaseModel):
    """历届学生摘要（列表/匹配结果用）。"""

    id: str
    name: str
    major: str = ""
    grad_year: str = ""
    destinations: list[Destination] = []
    city: str = ""  # 主要去向城市（检索冗余字段）
    tags: list[str] = []  # 经历标签（证书/实习/方向等）


class AlumniProfile(AlumniBrief):
    """历届学生全量画像。"""

    gender: str = ""
    degree: str = ""
    college: str = ""
    gpa: float | None = None
    rank: str = ""
    cet4: int | None = None
    cet6: int | None = None
    certificates: list[str] = []
    skills: list[str] = []
    projects: list[Experience] = []
    internships: list[Experience] = []
    awards: list[str] = []
    region_intent: str = ""  # 地域意向（西北/西南/华中/华北/华东/华南/东北）
    note: str = ""
    source: str = "mock"
    created_by: str = ""
    created_at: str = ""
    updated_by: str = ""
    updated_at: str = ""


class AlumniPage(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "total": 16,
                    "items": [
                        {
                            "id": "201610700001",
                            "name": "赵一鸣",
                            "major": "计算机科学与技术",
                            "grad_year": "2020",
                            "destinations": [
                                {
                                    "type": "就业",
                                    "organization": "华为技术有限公司",
                                    "position": "Java 后端开发工程师",
                                    "city": "西安",
                                    "start": "2020.07",
                                    "end": "",
                                }
                            ],
                            "city": "西安",
                            "tags": ["后端开发", "Java", "数据库"],
                        }
                    ],
                }
            ]
        }
    )
    total: int
    items: list[AlumniBrief] = []


class DestinationIn(BaseModel):
    """录入用去向条目。"""

    type: DestinationType
    organization: str
    position: str = ""
    city: str = ""
    start: str = ""
    end: str = ""


class AlumniCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": "",
                    "name": "钱多多",
                    "major": "计算机科学与技术",
                    "grad_year": "2022",
                    "gpa": 3.4,
                    "skills": ["Java", "Spring Boot"],
                    "tags": ["后端开发", "Java"],
                    "destinations": [
                        {
                            "type": "就业",
                            "organization": "西安华为技术有限公司",
                            "position": "Java 后端开发工程师",
                            "city": "西安",
                        }
                    ],
                }
            ]
        }
    )
    id: str = Field(default="", description="历届学生学号，唯一；留空自动生成 alu_*")
    name: str = Field(description="姓名")
    gender: str = ""
    major: str = ""
    degree: str = "本科"
    college: str = ""
    grad_year: str = ""
    gpa: float | None = Field(default=None, ge=0, le=5)
    rank: str = ""
    cet4: int | None = Field(default=None, ge=0, le=990)
    cet6: int | None = Field(default=None, ge=0, le=990)
    certificates: list[str] = []
    skills: list[str] = []
    projects: list[Experience] = []
    internships: list[Experience] = []
    awards: list[str] = []
    destinations: list[DestinationIn] = []
    tags: list[str] = []
    region_intent: str = ""
    note: str = ""


class AlumniPatch(BaseModel):
    """人工维护：所有字段可选，仅更新显式提供的字段（含显式置空）。"""

    name: str | None = None
    gender: str | None = None
    major: str | None = None
    degree: str | None = None
    college: str | None = None
    grad_year: str | None = None
    gpa: float | None = Field(default=None, ge=0, le=5)
    rank: str | None = None
    cet4: int | None = Field(default=None, ge=0, le=990)
    cet6: int | None = Field(default=None, ge=0, le=990)
    certificates: list[str] | None = None
    skills: list[str] | None = None
    projects: list[Experience] | None = None
    internships: list[Experience] | None = None
    awards: list[str] | None = None
    destinations: list[DestinationIn] | None = None
    tags: list[str] | None = None
    city: str | None = None
    region_intent: str | None = None
    note: str | None = None


class DeleteResult(BaseModel):
    deleted: bool = True
    id: str = ""


class MatchDimension(BaseModel):
    """一条匹配分项：名称、得分、权重、依据（每条结论可溯源）。"""

    name: str
    score: int
    weight: int
    evidence: str = ""


class AlumniMatch(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "alumni": {
                        "id": "201610700001",
                        "name": "赵一鸣",
                        "major": "计算机科学与技术",
                        "grad_year": "2020",
                        "destinations": [
                            {
                                "type": "就业",
                                "organization": "华为技术有限公司",
                                "position": "Java 后端开发工程师",
                                "city": "西安",
                                "start": "2020.07",
                                "end": "",
                            }
                        ],
                        "city": "西安",
                        "tags": ["后端开发", "Java", "数据库"],
                    },
                    "score": 82,
                    "dimensions": [
                        {"name": "专业相关", "score": 25, "weight": 25, "evidence": "专业相同：计算机科学与技术"},
                        {"name": "经历标签重合", "score": 20, "weight": 30, "evidence": "共同标签：后端开发、Java（2/3）"},
                    ],
                    "summary": "赵一鸣（2020届）就业于华为技术有限公司（Java 后端开发工程师），与张晨经历相近。",
                }
            ]
        }
    )
    alumni: AlumniBrief
    score: int = 0  # 0-100
    dimensions: list[MatchDimension] = []
    summary: str = ""


class MatchResult(BaseModel):
    """4.1 参考历届学生信息：按匹配度降序的相似案例列表。"""

    student_id: str
    matches: list[AlumniMatch] = []
    generated_at: str = ""
