"""本地业务样例数据库初始化。"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import Engine, create_engine, text

from app.core.config import get_settings
from app.services.seed_data import EMPLOYEES, PAYROLL_RECORDS


def ensure_business_database() -> None:
    """创建本地 SQLite 业务表结构，不修改已有业务数据。"""
    settings = get_settings()
    db_path = Path(settings.business_db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(db_path)
    try:
        cursor = connection.cursor()
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS employees (
                user_id TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                department TEXT NOT NULL,
                manager_id TEXT,
                phone TEXT NOT NULL,
                id_card TEXT NOT NULL,
                annual_leave INTEGER NOT NULL,
                contract_end TEXT NOT NULL
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS payroll_records (
                record_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                payroll_month TEXT NOT NULL,
                base_salary REAL NOT NULL,
                bonus REAL NOT NULL,
                allowance REAL NOT NULL,
                tax REAL NOT NULL,
                social_security REAL NOT NULL,
                total_package REAL NOT NULL
            )
            """
        )
        # 商旅写操作幂等记录表：防止网络抖动重试或用户重复点击确认导致重复下单
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS travel_orders (
                idempotency_key TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                status TEXT NOT NULL,
                provider TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        # 会话与对话轮次持久化表
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                sources_json TEXT NOT NULL DEFAULT '[]',
                artifacts_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL
            )
            """
        )
        # 知识库文档主表（替代旧版 knowledge_metadata.json 文件直写，提供 ACID 事务与并发安全）
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS knowledge_documents (
                doc_id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                source_file TEXT NOT NULL,
                department TEXT NOT NULL DEFAULT '',
                visibility_scope TEXT NOT NULL DEFAULT 'department',
                owner_user_id TEXT NOT NULL DEFAULT '',
                project_ids_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'active',
                version TEXT NOT NULL DEFAULT 'v1.0',
                is_latest INTEGER NOT NULL DEFAULT 1,
                effective_at TEXT NOT NULL DEFAULT '',
                expires_at TEXT NOT NULL DEFAULT '',
                upload_time TEXT NOT NULL,
                checksum TEXT NOT NULL DEFAULT '',
                doc_type TEXT NOT NULL DEFAULT 'txt',
                chunk_count INTEGER NOT NULL DEFAULT 0,
                storage_path TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        # 知识库父子分块表（替代旧版 local_index.json，持久化子块、回填父块、表格标记与完整 ACL 镜像字段）
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS knowledge_chunks (
                chunk_id TEXT PRIMARY KEY,
                doc_id TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                parent_id TEXT NOT NULL DEFAULT '',
                page_content TEXT NOT NULL,
                parent_content TEXT NOT NULL DEFAULT '',
                source_file TEXT NOT NULL DEFAULT '',
                section_path TEXT NOT NULL DEFAULT '',
                page_num INTEGER NOT NULL DEFAULT 1,
                token_count INTEGER NOT NULL DEFAULT 0,
                parent_token_count INTEGER NOT NULL DEFAULT 0,
                is_table_chunk INTEGER NOT NULL DEFAULT 0,
                department TEXT NOT NULL DEFAULT '',
                visibility_scope TEXT NOT NULL DEFAULT 'department',
                owner_user_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                version TEXT NOT NULL DEFAULT 'v1.0',
                is_latest INTEGER NOT NULL DEFAULT 1,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_kc_doc_id ON knowledge_chunks(doc_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_kc_acl ON knowledge_chunks(status, is_latest, visibility_scope, department)"
        )
        # 企业级检索安全审计日志表（持久化脱敏查询、命中文档与 ACL 阻断证据）
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS retrieval_audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL DEFAULT '',
                user_roles_json TEXT NOT NULL DEFAULT '[]',
                client_ip TEXT NOT NULL DEFAULT '',
                masked_query TEXT NOT NULL,
                matched_doc_ids_json TEXT NOT NULL DEFAULT '[]',
                blocked_doc_ids_json TEXT NOT NULL DEFAULT '[]',
                deny_reason TEXT NOT NULL DEFAULT '',
                fallback_triggered TEXT NOT NULL DEFAULT '',
                top_score REAL NOT NULL DEFAULT 0.0,
                latency_ms REAL NOT NULL DEFAULT 0.0,
                created_at TEXT NOT NULL
            )
            """
        )
        # 异步文档解析入库任务表（支持大 PDF 后台排队解析与进度轮询）
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS knowledge_ingestion_jobs (
                job_id TEXT PRIMARY KEY,
                doc_id TEXT NOT NULL DEFAULT '',
                filename TEXT NOT NULL,
                department TEXT NOT NULL,
                submitted_by TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                chunk_count INTEGER NOT NULL DEFAULT 0,
                error_message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.commit()
    finally:
        connection.close()


def seed_business_database() -> None:
    """显式、幂等地写入本地演示业务数据，不覆盖已有记录。"""
    settings = get_settings()
    db_path = Path(settings.business_db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    ensure_business_database()

    with sqlite3.connect(db_path) as connection:
        connection.executemany(
            """
            INSERT OR IGNORE INTO employees (
                user_id, username, name, role, department, manager_id, phone,
                id_card, annual_leave, contract_end
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    employee["user_id"],
                    employee["username"],
                    employee["name"],
                    employee["role"],
                    employee["department"],
                    employee["manager_id"],
                    employee["phone"],
                    employee["id_card"],
                    employee["annual_leave"],
                    employee["contract_end"],
                )
                for employee in EMPLOYEES
            ],
        )
        connection.executemany(
            """
            INSERT OR IGNORE INTO payroll_records (
                record_id, user_id, payroll_month, base_salary, bonus,
                allowance, tax, social_security, total_package
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    record["record_id"],
                    record["user_id"],
                    record["payroll_month"],
                    record["base_salary"],
                    record["bonus"],
                    record["allowance"],
                    record["tax"],
                    record["social_security"],
                    record["total_package"],
                )
                for record in PAYROLL_RECORDS
            ],
        )


def build_database_engine(database_url: str) -> Engine:
    """按数据库类型创建 SQLAlchemy Engine。"""
    settings = get_settings()
    if database_url.startswith("sqlite"):
        return create_engine(database_url, future=True)
    return create_engine(
        database_url,
        future=True,
        connect_args={"connect_timeout": settings.postgres_connect_timeout_seconds},
        pool_pre_ping=True,
    )


def ensure_postgres_business_database() -> None:
    """当 PostgreSQL 可用时创建业务表结构，不修改已有业务数据。"""
    settings = get_settings()
    engine = build_database_engine(settings.postgres_database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS employees (
                        user_id TEXT PRIMARY KEY,
                        username TEXT NOT NULL,
                        name TEXT NOT NULL,
                        role TEXT NOT NULL,
                        department TEXT NOT NULL,
                        manager_id TEXT,
                        phone TEXT NOT NULL,
                        id_card TEXT NOT NULL,
                        annual_leave INTEGER NOT NULL,
                        contract_end TEXT NOT NULL
                    )
                    """
                )
            )
            connection.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS payroll_records (
                        record_id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        payroll_month TEXT NOT NULL,
                        base_salary DOUBLE PRECISION NOT NULL,
                        bonus DOUBLE PRECISION NOT NULL,
                        allowance DOUBLE PRECISION NOT NULL,
                        tax DOUBLE PRECISION NOT NULL,
                        social_security DOUBLE PRECISION NOT NULL,
                        total_package DOUBLE PRECISION NOT NULL
                    )
                    """
                )
            )
            connection.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS travel_orders (
                        idempotency_key TEXT PRIMARY KEY,
                        order_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        provider TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
            )
            connection.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS chat_sessions (
                        session_id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        title TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
            )
            connection.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS chat_turns (
                        id BIGSERIAL PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        role TEXT NOT NULL,
                        content TEXT NOT NULL,
                        sources_json TEXT NOT NULL DEFAULT '[]',
                        artifacts_json TEXT NOT NULL DEFAULT '[]',
                        created_at TEXT NOT NULL
                    )
                    """
                )
            )
            connection.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS knowledge_documents (
                        doc_id TEXT PRIMARY KEY,
                        title TEXT NOT NULL DEFAULT '',
                        source_file TEXT NOT NULL,
                        department TEXT NOT NULL DEFAULT '',
                        visibility_scope TEXT NOT NULL DEFAULT 'department',
                        owner_user_id TEXT NOT NULL DEFAULT '',
                        project_ids_json TEXT NOT NULL DEFAULT '[]',
                        status TEXT NOT NULL DEFAULT 'active',
                        version TEXT NOT NULL DEFAULT 'v1.0',
                        is_latest BOOLEAN NOT NULL DEFAULT TRUE,
                        effective_at TEXT NOT NULL DEFAULT '',
                        expires_at TEXT NOT NULL DEFAULT '',
                        upload_time TEXT NOT NULL,
                        checksum TEXT NOT NULL DEFAULT '',
                        doc_type TEXT NOT NULL DEFAULT 'txt',
                        chunk_count INTEGER NOT NULL DEFAULT 0,
                        storage_path TEXT NOT NULL DEFAULT '',
                        metadata_json TEXT NOT NULL DEFAULT '{}'
                    )
                    """
                )
            )
            connection.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS knowledge_chunks (
                        chunk_id TEXT PRIMARY KEY,
                        doc_id TEXT NOT NULL,
                        chunk_index INTEGER NOT NULL,
                        parent_id TEXT NOT NULL DEFAULT '',
                        page_content TEXT NOT NULL,
                        parent_content TEXT NOT NULL DEFAULT '',
                        source_file TEXT NOT NULL DEFAULT '',
                        section_path TEXT NOT NULL DEFAULT '',
                        page_num INTEGER NOT NULL DEFAULT 1,
                        token_count INTEGER NOT NULL DEFAULT 0,
                        parent_token_count INTEGER NOT NULL DEFAULT 0,
                        is_table_chunk BOOLEAN NOT NULL DEFAULT FALSE,
                        department TEXT NOT NULL DEFAULT '',
                        visibility_scope TEXT NOT NULL DEFAULT 'department',
                        owner_user_id TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'active',
                        version TEXT NOT NULL DEFAULT 'v1.0',
                        is_latest BOOLEAN NOT NULL DEFAULT TRUE,
                        metadata_json TEXT NOT NULL DEFAULT '{}'
                    )
                    """
                )
            )
            connection.execute(
                text("CREATE INDEX IF NOT EXISTS idx_pg_kc_doc_id ON knowledge_chunks(doc_id)")
            )
            connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_pg_kc_acl ON knowledge_chunks(status, is_latest, visibility_scope, department)"
                )
            )
            connection.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS retrieval_audit_logs (
                        id BIGSERIAL PRIMARY KEY,
                        user_id TEXT NOT NULL DEFAULT '',
                        user_roles_json TEXT NOT NULL DEFAULT '[]',
                        client_ip TEXT NOT NULL DEFAULT '',
                        masked_query TEXT NOT NULL,
                        matched_doc_ids_json TEXT NOT NULL DEFAULT '[]',
                        blocked_doc_ids_json TEXT NOT NULL DEFAULT '[]',
                        deny_reason TEXT NOT NULL DEFAULT '',
                        fallback_triggered TEXT NOT NULL DEFAULT '',
                        top_score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                        latency_ms DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                        created_at TEXT NOT NULL
                    )
                    """
                )
            )
            connection.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS knowledge_ingestion_jobs (
                        job_id TEXT PRIMARY KEY,
                        doc_id TEXT NOT NULL DEFAULT '',
                        filename TEXT NOT NULL,
                        department TEXT NOT NULL,
                        submitted_by TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL,
                        chunk_count INTEGER NOT NULL DEFAULT 0,
                        error_message TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
            )
    finally:
        engine.dispose()


def seed_postgres_business_database() -> None:
    """显式、幂等地写入 PostgreSQL 演示数据，不覆盖已有记录。"""
    settings = get_settings()
    engine = build_database_engine(settings.postgres_database_url)
    try:
        ensure_postgres_business_database()
        with engine.begin() as connection:
            for employee in EMPLOYEES:
                connection.execute(
                    text(
                        """
                        INSERT INTO employees (
                            user_id, username, name, role, department, manager_id,
                            phone, id_card, annual_leave, contract_end
                        ) VALUES (
                            :user_id, :username, :name, :role, :department, :manager_id,
                            :phone, :id_card, :annual_leave, :contract_end
                        ) ON CONFLICT (user_id) DO NOTHING
                        """
                    ),
                    employee,
                )
            for record in PAYROLL_RECORDS:
                connection.execute(
                    text(
                        """
                        INSERT INTO payroll_records (
                            record_id, user_id, payroll_month, base_salary, bonus,
                            allowance, tax, social_security, total_package
                        ) VALUES (
                            :record_id, :user_id, :payroll_month, :base_salary, :bonus,
                            :allowance, :tax, :social_security, :total_package
                        ) ON CONFLICT (record_id) DO NOTHING
                        """
                    ),
                    record,
                )
    finally:
        engine.dispose()


@contextmanager
def get_sqlite_connection() -> Iterator[sqlite3.Connection]:
    """获取本地样例数据库连接。"""
    ensure_business_database()
    connection = sqlite3.connect(get_settings().business_db_path)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
    finally:
        connection.close()
