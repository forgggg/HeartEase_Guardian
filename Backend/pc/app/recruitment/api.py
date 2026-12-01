from typing import Annotated

from fastapi import APIRouter, Depends, Query

from .. import audit
from ..errors import error_responses
from ..identity import CurrentUser, get_current_user
from ..student_profiles import get_matching_profile
from .models import CatalogId, Decision, RecruitmentMatches
from .service import find_matches

router = APIRouter(prefix="/recruitment", tags=["招聘匹配"])


@router.get(
    "/matches",
    response_model=RecruitmentMatches,
    summary="4.2 根据共享学生画像查询匹配的招聘企业和岗位",
    responses=error_responses(401, 403, 404, 503),
)
def recruitment_matches(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    student_id: Annotated[str, Query(min_length=1, max_length=32, examples=["202210700001"])],
    role_ids: Annotated[list[CatalogId] | None, Query(
        max_length=20, description="仅查询指定岗位方向，可重复传参；省略时查询所有方向",
    )] = None,
    status: Annotated[Decision, Query(description="选择要分页查看的岗位状态")] = "eligible",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=2_147_483_647)] = 0,
) -> RecruitmentMatches:
    profile = get_matching_profile(student_id, user)
    result = find_matches(profile, role_ids or [], status, limit, offset)
    audit.record(
        user.id, audit.RECRUITMENT_MATCH, "student", student_id,
        {"job_count": result.job_count, "company_count": result.company_count},
    )
    return result
