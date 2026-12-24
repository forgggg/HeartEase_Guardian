"""将招聘样例导入已初始化的 MySQL 开发库。"""

import sys
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.recruitment.seed import (  # noqa: E402
    RecruitmentSeedError, import_mock_records, read_mock_records,
)
from app.storage.db import engine  # noqa: E402


def main() -> None:
    config = settings()
    if config.app_env.strip().lower() == "prod":
        raise SystemExit("请在开发或测试环境导入模拟招聘数据")
    if not config.database_url.strip():
        raise SystemExit("请配置 DATABASE_URL，并先用 RECRUITMENT_BACKEND=mysql 执行 scripts/init_db.py")
    try:
        companies, jobs = read_mock_records(config.mock_dir)
        with engine().begin() as conn:
            import_mock_records(conn, companies, jobs)
    except RecruitmentSeedError as exc:
        raise SystemExit(str(exc)) from exc
    except SQLAlchemyError as exc:
        raise SystemExit(f"导入失败（{type(exc).__name__}），请检查连接并确认已用 RECRUITMENT_BACKEND=mysql 初始化招聘表") from exc
    print(f"已导入 {len(companies)} 家企业、{len(jobs)} 个岗位")


if __name__ == "__main__":
    main()
