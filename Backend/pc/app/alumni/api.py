"""鹏程模块1 · 历届学生信息查询：HTTP 接口。

本次新增文件。挂载方式：app/api.py 末尾 include_router（见该文件的
“模块1 · 历届学生信息”标注段）。

权限约定（需求文档 3.用户与角色）：
- 读（检索/详情/相似案例）：任意已认证角色；
- 写（录入/维护/删除）：就业指导中心（role=career）或管理员。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from .. import audit
from ..data import source
from ..errors import AppError, error_responses
from ..identity import CurrentUser, get_current_user, require_access
from ..models import StudentProfile
from ..util import new_id, now
from . import matching, store
from .models import (
    AlumniCreate,
    AlumniPage,
    AlumniPatch,
    AlumniProfile,
    DeleteResult,
    Destination,
    MatchResult,
)

router = APIRouter()

TAG = "历届学生"
TAG_DESC = "模块1 · 4.1：历届学生知识库检索、录入维护、相似案例匹配"


def _require_maintainer(user: CurrentUser) -> None:
    """写入仅限就业指导中心 / 管理员。"""
    if user.role in {"career", "admin"}:
        return
    audit.record(
        user.id,
        audit.ALUMNI_WRITE_DENIED,
        "alumni",
        "",
        {"code": "FORBIDDEN_ALUMNI_WRITE"},
    )
    raise AppError(
        403,
        "FORBIDDEN_ALUMNI_WRITE",
        f"{user.name} 无权维护历届学生信息",
        "录入/修改/删除仅限就业指导中心（role=career）或管理员",
    )


def _student(student_id: str) -> StudentProfile:
    try:
        return source.profile(student_id)
    except KeyError:
        raise AppError(404, "STUDENT_NOT_FOUND", f"学生不存在：{student_id}")


@router.get(
    "/alumni",
    response_model=AlumniPage,
    tags=[TAG],
    summary="历届学生检索（姓名/学号/去向/城市/标签/专业）",
    responses=error_responses(401),
)
def list_alumni(
    q: str = Query("", description="关键词：姓名/学号/公司/岗位/院校/城市"),
    destination_type: str = Query("", description="去向类型：就业 / 升学 / 实习"),
    major: str = Query("", description="专业，如 计算机科学与技术"),
    city: str = Query("", description="去向城市，如 西安"),
    tag: str = Query("", description="经历标签，如 后端开发"),
    grad_year: str = Query("", description="毕业年份，如 2020"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: CurrentUser = Depends(get_current_user),
) -> AlumniPage:
    total, items = store.search(
        q=q.strip(),
        destination_type=destination_type.strip(),
        major=major.strip(),
        city=city.strip(),
        tag=tag.strip(),
        grad_year=grad_year.strip(),
        limit=limit,
        offset=offset,
    )
    return AlumniPage(total=total, items=items)


@router.get(
    "/alumni/match/{student_id}",
    response_model=MatchResult,
    tags=[TAG],
    summary="4.1 参考历届学生信息：按匹配度给出相似学长案例（可溯源）",
    responses=error_responses(401, 403, 404, 503),
)
def match_alumni(
    student_id: str,
    top_n: int = Query(5, ge=1, le=20, description="返回相似案例条数"),
    user: CurrentUser = Depends(get_current_user),
) -> MatchResult:
    require_access(user, student_id)
    student = _student(student_id)
    matches = matching.similar_students(student, top_n)
    audit.record(
        user.id,
        audit.ALUMNI_MATCH,
        "student",
        student_id,
        {"top_n": top_n, "matches": len(matches)},
    )
    return MatchResult(
        student_id=student_id, matches=matches, generated_at=now()
    )


@router.get(
    "/alumni/{alumni_id}",
    response_model=AlumniProfile,
    tags=[TAG],
    summary="历届学生详情（含去向与经历标签）",
    responses=error_responses(401, 404),
)
def get_alumni(
    alumni_id: str, user: CurrentUser = Depends(get_current_user)
) -> AlumniProfile:
    profile = store.get(alumni_id)
    if profile is None:
        raise AppError(404, "ALUMNI_NOT_FOUND", f"历届学生不存在：{alumni_id}")
    audit.record(user.id, audit.ALUMNI_VIEW, "alumni", alumni_id)
    return profile


@router.post(
    "/alumni",
    response_model=AlumniProfile,
    status_code=201,
    tags=[TAG],
    summary="录入历届学生去向（就业指导中心）",
    responses=error_responses(401, 403, 409),
)
def create_alumni(
    body: AlumniCreate, user: CurrentUser = Depends(get_current_user)
) -> AlumniProfile:
    _require_maintainer(user)
    alumni_id = body.id.strip() or new_id("alu")
    if store.get(alumni_id) is not None:
        raise AppError(409, "ALUMNI_EXISTS", f"学号已存在：{alumni_id}")

    data = body.model_dump(exclude={"id", "destinations"})
    destinations = [Destination(**d.model_dump()) for d in body.destinations]
    profile = AlumniProfile(
        id=alumni_id,
        **data,
        destinations=destinations,
        city=destinations[0].city if destinations else "",
        source="manual",
        created_by=user.id,
        created_at=now(),
    )
    store.create(profile)
    audit.record(
        user.id,
        audit.ALUMNI_CREATE,
        "alumni",
        alumni_id,
        {"destinations": len(profile.destinations)},
    )
    return profile


@router.patch(
    "/alumni/{alumni_id}",
    response_model=AlumniProfile,
    tags=[TAG],
    summary="维护历届学生信息（就业指导中心）",
    responses=error_responses(401, 403, 404),
)
def patch_alumni(
    alumni_id: str,
    patch: AlumniPatch,
    user: CurrentUser = Depends(get_current_user),
) -> AlumniProfile:
    _require_maintainer(user)
    try:
        updated = store.update(alumni_id, patch, user.id)
    except KeyError:
        raise AppError(404, "ALUMNI_NOT_FOUND", f"历届学生不存在：{alumni_id}")
    audit.record(
        user.id,
        audit.ALUMNI_UPDATE,
        "alumni",
        alumni_id,
        {"fields": sorted(patch.model_dump(exclude_unset=True))},
    )
    return updated


@router.delete(
    "/alumni/{alumni_id}",
    response_model=DeleteResult,
    tags=[TAG],
    summary="删除历届学生记录（就业指导中心）",
    responses=error_responses(401, 403, 404),
)
def delete_alumni(
    alumni_id: str, user: CurrentUser = Depends(get_current_user)
) -> DeleteResult:
    _require_maintainer(user)
    if not store.delete(alumni_id):
        raise AppError(404, "ALUMNI_NOT_FOUND", f"历届学生不存在：{alumni_id}")
    audit.record(user.id, audit.ALUMNI_DELETE, "alumni", alumni_id)
    return DeleteResult(deleted=True, id=alumni_id)
