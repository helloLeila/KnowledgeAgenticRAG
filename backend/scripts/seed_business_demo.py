"""显式导入本地或 PostgreSQL 演示业务数据。"""

from __future__ import annotations

import argparse

from app.core.config import get_settings
from app.core.database import seed_business_database, seed_postgres_business_database


def main() -> None:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="幂等导入演示业务数据，不覆盖已有记录。")
    parser.add_argument(
        "--backend",
        choices=("sqlite", "postgres"),
        default=settings.normalized_business_db_backend,
        help="目标数据库；默认读取 BUSINESS_DB_BACKEND 配置。",
    )
    args = parser.parse_args()
    if args.backend == "auto":
        parser.error("BUSINESS_DB_BACKEND=auto 不明确；请设置 sqlite 或 postgres，或显式传入 --backend。")

    if args.backend == "sqlite":
        seed_business_database()
    else:
        seed_postgres_business_database()
    print(f"演示业务数据已幂等导入：{args.backend}")


if __name__ == "__main__":
    main()
