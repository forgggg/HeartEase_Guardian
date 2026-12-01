from __future__ import annotations

import logging
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import QueuePool

from ..config import settings
from ..data.mock_store import load as load_mock
from ..errors import AppError
from ..models import StudentMatchProfile
from ..storage.db import engine as mysql_engine
from ..util import TZ
from .models import Decision, JobMatch, RecruitmentMatches
from .query import fetch_matches
from .seed import RecruitmentSeedError, import_mock_records, read_mock_records
from .tables import metadata

logger = logging.getLogger(__name__)


@lru_cache
def _mock_engine(root: Path) -> Engine:
    companies, jobs = read_mock_records(root)
    # 池中的各连接共享同一个进程内数据库。
    db = create_engine(
        f"sqlite:///file:pc_recruitment_{uuid4().hex}?mode=memory&cache=shared&uri=true",
        connect_args={"check_same_thread": False},
        poolclass=QueuePool,
    )

    @event.listens_for(db, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON").close()

    try:
        with db.begin() as conn:
            metadata.create_all(conn)
            import_mock_records(conn, companies, jobs)
    except (SQLAlchemyError, RecruitmentSeedError):
        db.dispose()
        raise
    return db


def find_matches(
    profile: StudentMatchProfile, role_ids: list[str], status: Decision, limit: int, offset: int,
) -> RecruitmentMatches:
    config = settings()
    backend = config.recruitment_backend
    if backend == "mysql" and not config.database_url.strip():
        raise AppError(503, "RECRUITMENT_UNAVAILABLE", "招聘数据库未配置", "请配置 DATABASE_URL")

    as_of = config.recruitment_as_of
    if as_of is None and backend == "mock":
        snapshot = load_mock().fixed_profiles
        if snapshot is None or snapshot.as_of is None:
            raise AppError(503, "RECRUITMENT_UNAVAILABLE", "招聘样例缺少演示日期")
        as_of = snapshot.as_of
    if as_of is None:
        as_of = datetime.now(TZ).date()

    try:
        db = _mock_engine(config.mock_dir) if backend == "mock" else mysql_engine()
        if backend == "mysql":
            # 计数、分页和分页条件明细使用同一个读取快照。
            db = db.execution_options(isolation_level="REPEATABLE READ")
        with db.begin() as conn:
            counts, items = fetch_matches(conn, profile, as_of, role_ids, status, limit, offset)
    except (SQLAlchemyError, RecruitmentSeedError, ImportError) as exc:
        logger.warning("recruitment.unavailable %s %s", backend, type(exc).__name__)
        raise AppError(
            503, "RECRUITMENT_UNAVAILABLE", "招聘数据暂不可用",
            "请检查招聘样例或 MySQL 连接和迁移状态",
        ) from exc

    count_key = {
        "eligible": "job_count",
        "needs_confirmation": "pending_job_count",
        "ineligible": "ineligible_job_count",
    }[status]
    return RecruitmentMatches(
        student_id=profile.student_id, as_of=as_of, data_source=backend,
        student_dataset_version=profile.dataset_version, status=status, total=counts[count_key],
        limit=limit, offset=offset, items=items, **counts,
    )


def collect_matches(
    profile: StudentMatchProfile, role_ids: list[str],
) -> tuple[RecruitmentMatches, list[JobMatch], list[JobMatch]]:
    """就业咨询读取完整的符合条件和待确认清单。"""
    page_size = 100
    first = find_matches(profile, role_ids, "eligible", page_size, 0)
    eligible = list(first.items)
    for offset in range(page_size, first.total, page_size):
        eligible.extend(find_matches(profile, role_ids, "eligible", page_size, offset).items)
    pending = []
    for offset in range(0, first.pending_job_count, page_size):
        pending.extend(find_matches(profile, role_ids, "needs_confirmation", page_size, offset).items)
    return first, eligible, pending
