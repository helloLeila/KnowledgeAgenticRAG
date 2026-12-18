"""知识库关系型持久化仓储（KnowledgeRepository）。

彻底替代早期原型将文档元数据与分块塞进 `knowledge_metadata.json` / `local_index.json` 的做法：
1. 主存储采用关系型数据库（在线环境直连 PostgreSQL，隔离单测环境自动使用临时 SQLite）：
   - `knowledge_documents`：文档主数据、checksum、部门、四级可见性（public/department/project/private）、版本与生命周期状态；
   - `knowledge_chunks`：Parent-Child 两级父子分块（子块 `page_content` + 完整回填父块 `parent_content` + 表格标记 + 完整 ACL 镜像字段）；
   - `retrieval_audit_logs`：每次检索的脱敏查询、命中文档、ACL 拦截文档、耗时与最高分安全审计记录；
   - `knowledge_ingestion_jobs`：大文档异步解析入库任务状态追踪。
2. 事务一致性：
   文档权限、可见范围或版本变更时，在同一数据库事务内原子同步 `knowledge_documents` 与关联的全部 `knowledge_chunks` 镜像列，消除权限变更窗口漏洞。
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

from langchain_core.documents import Document
from sqlalchemy import Engine, text

from app.core.config import get_settings
from app.core.database import (
    build_database_engine,
    ensure_business_database,
    ensure_postgres_business_database,
)
from app.models.knowledge_retrieval import AccessAuditLog

logger = logging.getLogger(__name__)


class KnowledgeRepository:
    """企业知识库元数据、父子分块、检索审计与异步入库任务的关系型数据库仓储。"""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._backend, self._database_url = self._resolve_database_url()
        self._engine: Engine = build_database_engine(self._database_url)

    @property
    def backend_name(self) -> str:
        """返回当前生效的关系型存储引擎名称（`postgres` 或 `sqlite`）。"""
        return self._backend

    def _resolve_database_url(self) -> tuple[str, str]:
        backend = self._settings.normalized_business_db_backend
        if backend in {"auto", "postgres"}:
            try:
                ensure_postgres_business_database()
                return "postgres", self._settings.postgres_database_url
            except Exception as exc:
                logger.warning("PostgreSQL 知识库表初始化不可达，回退 SQLite：%s", exc)
                if backend == "postgres" or self._settings.app_env == "production":
                    raise
        ensure_business_database()
        return "sqlite", self._settings.business_database_url

    # === （一）文档元数据表 knowledge_documents ===

    def upsert_document(self, doc_meta: dict[str, Any]) -> None:
        """新增或幂等更新单篇文档元数据（ACID 事务写入）。"""
        doc_id = str(doc_meta["doc_id"])
        source_file = str(doc_meta.get("source_file") or doc_meta.get("filename") or "")
        title = str(doc_meta.get("title") or source_file)
        project_ids = list(doc_meta.get("project_ids") or [])
        is_latest_bool = bool(doc_meta.get("is_latest", True))
        is_latest_val: Any = is_latest_bool if self._backend == "postgres" else (1 if is_latest_bool else 0)

        canonical = dict(doc_meta)
        canonical.setdefault("source_file", source_file)
        canonical.setdefault("title", title)
        canonical["is_latest"] = is_latest_bool
        canonical["project_ids"] = project_ids

        params = {
            "doc_id": doc_id,
            "title": title,
            "source_file": source_file,
            "department": str(doc_meta.get("department", "")),
            "visibility_scope": str(doc_meta.get("visibility_scope", "department")),
            "owner_user_id": str(doc_meta.get("owner_user_id", "")),
            "project_ids_json": json.dumps(project_ids, ensure_ascii=False),
            "status": str(doc_meta.get("status", "active")),
            "version": str(doc_meta.get("version", "v1.0")),
            "is_latest": is_latest_val,
            "effective_at": str(doc_meta.get("effective_at") or doc_meta.get("upload_time") or ""),
            "expires_at": str(doc_meta.get("expires_at") or ""),
            "upload_time": str(doc_meta.get("upload_time") or datetime.now(timezone.utc).isoformat()),
            "checksum": str(doc_meta.get("checksum", "")),
            "doc_type": str(doc_meta.get("doc_type", "txt")),
            "chunk_count": int(doc_meta.get("chunk_count", 0)),
            "storage_path": str(doc_meta.get("storage_path", "")),
            "metadata_json": json.dumps(canonical, ensure_ascii=False),
        }

        sql = """
        INSERT INTO knowledge_documents (
            doc_id, title, source_file, department, visibility_scope, owner_user_id,
            project_ids_json, status, version, is_latest, effective_at, expires_at,
            upload_time, checksum, doc_type, chunk_count, storage_path, metadata_json
        ) VALUES (
            :doc_id, :title, :source_file, :department, :visibility_scope, :owner_user_id,
            :project_ids_json, :status, :version, :is_latest, :effective_at, :expires_at,
            :upload_time, :checksum, :doc_type, :chunk_count, :storage_path, :metadata_json
        )
        ON CONFLICT (doc_id) DO UPDATE SET
            title = EXCLUDED.title,
            source_file = EXCLUDED.source_file,
            department = EXCLUDED.department,
            visibility_scope = EXCLUDED.visibility_scope,
            owner_user_id = EXCLUDED.owner_user_id,
            project_ids_json = EXCLUDED.project_ids_json,
            status = EXCLUDED.status,
            version = EXCLUDED.version,
            is_latest = EXCLUDED.is_latest,
            effective_at = EXCLUDED.effective_at,
            expires_at = EXCLUDED.expires_at,
            upload_time = EXCLUDED.upload_time,
            checksum = EXCLUDED.checksum,
            doc_type = EXCLUDED.doc_type,
            chunk_count = EXCLUDED.chunk_count,
            storage_path = EXCLUDED.storage_path,
            metadata_json = EXCLUDED.metadata_json
        """
        with self._engine.begin() as conn:
            conn.execute(text(sql), params)
        self._mirror_legacy_json_if_testing()

    def bulk_upsert_documents(self, docs: list[dict[str, Any]]) -> None:
        """批量事务写入多篇文档元数据。"""
        for doc in docs:
            self.upsert_document(doc)

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        """按 doc_id 查询单篇文档完整元数据。"""
        with self._engine.begin() as conn:
            row = conn.execute(
                text("SELECT * FROM knowledge_documents WHERE doc_id = :doc_id"),
                {"doc_id": doc_id},
            ).mappings().first()
        if not row:
            return None
        return self._row_to_doc_dict(dict(row))

    def list_documents(self) -> list[dict[str, Any]]:
        """从关系型数据库读取全部知识文档清单。"""
        with self._engine.begin() as conn:
            rows = conn.execute(
                text("SELECT * FROM knowledge_documents ORDER BY upload_time ASC, doc_id ASC")
            ).mappings().all()
        return [self._row_to_doc_dict(dict(r)) for r in rows]

    def count_documents(self) -> int:
        with self._engine.begin() as conn:
            val = conn.execute(text("SELECT COUNT(*) FROM knowledge_documents")).scalar()
        return int(val or 0)

    def delete_document(self, doc_id: str) -> bool:
        """在同一数据库事务中删除文档主记录及其关联的全部父子分块记录。"""
        with self._engine.begin() as conn:
            conn.execute(text("DELETE FROM knowledge_chunks WHERE doc_id = :doc_id"), {"doc_id": doc_id})
            res = conn.execute(text("DELETE FROM knowledge_documents WHERE doc_id = :doc_id"), {"doc_id": doc_id})
            deleted = (res.rowcount or 0) > 0
        if deleted:
            self._mirror_legacy_json_if_testing()
        return deleted

    # === （二）父子分块表 knowledge_chunks ===

    def replace_all_chunks(self, documents: list[Document]) -> None:
        """全量重建替换数据库中的 `knowledge_chunks` 分块记录（单事务完成）。"""
        with self._engine.begin() as conn:
            conn.execute(text("DELETE FROM knowledge_chunks"))
            self._insert_chunks_in_tx(conn, documents)

    def replace_document_chunks(self, doc_id: str, chunks: list[Document]) -> None:
        """按 `doc_id` 增量替换单篇文档在数据库中的父子分块记录。"""
        with self._engine.begin() as conn:
            conn.execute(text("DELETE FROM knowledge_chunks WHERE doc_id = :doc_id"), {"doc_id": doc_id})
            self._insert_chunks_in_tx(conn, chunks)

    def delete_document_chunks(self, doc_id: str) -> None:
        with self._engine.begin() as conn:
            conn.execute(text("DELETE FROM knowledge_chunks WHERE doc_id = :doc_id"), {"doc_id": doc_id})

    def _insert_chunks_in_tx(self, conn: Any, chunks: list[Document]) -> None:
        if not chunks:
            return
        sql = """
        INSERT INTO knowledge_chunks (
            chunk_id, doc_id, chunk_index, parent_id, page_content, parent_content,
            source_file, section_path, page_num, token_count, parent_token_count,
            is_table_chunk, department, visibility_scope, owner_user_id,
            status, version, is_latest, metadata_json
        ) VALUES (
            :chunk_id, :doc_id, :chunk_index, :parent_id, :page_content, :parent_content,
            :source_file, :section_path, :page_num, :token_count, :parent_token_count,
            :is_table_chunk, :department, :visibility_scope, :owner_user_id,
            :status, :version, :is_latest, :metadata_json
        )
        ON CONFLICT (chunk_id) DO UPDATE SET
            page_content = EXCLUDED.page_content,
            parent_content = EXCLUDED.parent_content,
            section_path = EXCLUDED.section_path,
            page_num = EXCLUDED.page_num,
            token_count = EXCLUDED.token_count,
            parent_token_count = EXCLUDED.parent_token_count,
            is_table_chunk = EXCLUDED.is_table_chunk,
            department = EXCLUDED.department,
            visibility_scope = EXCLUDED.visibility_scope,
            owner_user_id = EXCLUDED.owner_user_id,
            status = EXCLUDED.status,
            version = EXCLUDED.version,
            is_latest = EXCLUDED.is_latest,
            metadata_json = EXCLUDED.metadata_json
        """
        is_pg = self._backend == "postgres"
        batch_params = []
        for idx, doc in enumerate(chunks, start=1):
            meta = dict(doc.metadata or {})
            doc_id = str(meta.get("doc_id", "unknown-doc"))
            chunk_id = str(meta.get("chunk_id") or f"{doc_id}-chunk-{idx}")
            meta["doc_id"] = doc_id
            meta["chunk_id"] = chunk_id
            is_table = bool(meta.get("is_table_chunk", False))
            is_latest = bool(meta.get("is_latest", True))
            batch_params.append(
                {
                    "chunk_id": chunk_id,
                    "doc_id": doc_id,
                    "chunk_index": int(meta.get("chunk_index", idx)),
                    "parent_id": str(meta.get("parent_id", "")),
                    "page_content": doc.page_content,
                    "parent_content": str(meta.get("parent_content", "") or doc.page_content),
                    "source_file": str(meta.get("source_file", "")),
                    "section_path": str(meta.get("section_path", "")),
                    "page_num": int(meta.get("page_num", 1)),
                    "token_count": int(meta.get("token_count", 0)),
                    "parent_token_count": int(meta.get("parent_token_count", 0)),
                    "is_table_chunk": is_table if is_pg else (1 if is_table else 0),
                    "department": str(meta.get("department", "")),
                    "visibility_scope": str(meta.get("visibility_scope", "department")),
                    "owner_user_id": str(meta.get("owner_user_id", "")),
                    "status": str(meta.get("status", "active")),
                    "version": str(meta.get("version", "v1.0")),
                    "is_latest": is_latest if is_pg else (1 if is_latest else 0),
                    "metadata_json": json.dumps(meta, ensure_ascii=False),
                }
            )
        conn.execute(text(sql), batch_params)

    def load_chunks(self, *, doc_id: str | None = None) -> list[Document]:
        """从数据库加载全部或指定文档的父子分块（供启动恢复 BM25 索引或后台分块审查接口使用）。"""
        with self._engine.begin() as conn:
            if doc_id:
                rows = conn.execute(
                    text("SELECT * FROM knowledge_chunks WHERE doc_id = :doc_id ORDER BY chunk_index ASC"),
                    {"doc_id": doc_id},
                ).mappings().all()
            else:
                rows = conn.execute(
                    text("SELECT * FROM knowledge_chunks ORDER BY doc_id ASC, chunk_index ASC")
                ).mappings().all()

        docs: list[Document] = []
        for r in rows:
            try:
                meta = json.loads(str(r["metadata_json"] or "{}"))
            except Exception:
                meta = {}
            # 以关系表权威列覆盖 JSON 快照中的动态治理列，确保权限/版本变更立即生效
            meta.update(
                {
                    "doc_id": str(r["doc_id"]),
                    "chunk_id": str(r["chunk_id"]),
                    "chunk_index": int(r["chunk_index"]),
                    "parent_id": str(r["parent_id"] or ""),
                    "parent_content": str(r["parent_content"] or r["page_content"]),
                    "source_file": str(r["source_file"] or ""),
                    "section_path": str(r["section_path"] or ""),
                    "page_num": int(r["page_num"] or 1),
                    "token_count": int(r["token_count"] or 0),
                    "parent_token_count": int(r["parent_token_count"] or 0),
                    "is_table_chunk": bool(r["is_table_chunk"]),
                    "department": str(r["department"] or ""),
                    "visibility_scope": str(r["visibility_scope"] or "department"),
                    "owner_user_id": str(r["owner_user_id"] or ""),
                    "status": str(r["status"] or "active"),
                    "version": str(r["version"] or "v1.0"),
                    "is_latest": bool(r["is_latest"]),
                }
            )
            docs.append(Document(page_content=str(r["page_content"]), metadata=meta))
        return docs

    def count_chunks(self) -> int:
        with self._engine.begin() as conn:
            val = conn.execute(text("SELECT COUNT(*) FROM knowledge_chunks")).scalar()
        return int(val or 0)

    def update_document_and_chunk_mirrors(self, doc_id: str, mirror_updates: dict[str, Any]) -> dict[str, Any] | None:
        """在同一数据库事务中原子更新文档及其全部子块的权限/状态/版本镜像列。"""
        existing = self.get_document(doc_id)
        if existing is None:
            return None

        merged = dict(existing)
        merged.update({k: v for k, v in mirror_updates.items() if v is not None})
        is_pg = self._backend == "postgres"
        is_latest_bool = bool(merged.get("is_latest", True))
        is_latest_db: Any = is_latest_bool if is_pg else (1 if is_latest_bool else 0)
        merged["is_latest"] = is_latest_bool

        with self._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE knowledge_documents
                    SET department = :department,
                        visibility_scope = :visibility_scope,
                        owner_user_id = :owner_user_id,
                        status = :status,
                        version = :version,
                        is_latest = :is_latest,
                        metadata_json = :metadata_json
                    WHERE doc_id = :doc_id
                    """
                ),
                {
                    "doc_id": doc_id,
                    "department": str(merged.get("department", "")),
                    "visibility_scope": str(merged.get("visibility_scope", "department")),
                    "owner_user_id": str(merged.get("owner_user_id", "")),
                    "status": str(merged.get("status", "active")),
                    "version": str(merged.get("version", "v1.0")),
                    "is_latest": is_latest_db,
                    "metadata_json": json.dumps(merged, ensure_ascii=False),
                },
            )
            conn.execute(
                text(
                    """
                    UPDATE knowledge_chunks
                    SET department = :department,
                        visibility_scope = :visibility_scope,
                        owner_user_id = :owner_user_id,
                        status = :status,
                        version = :version,
                        is_latest = :is_latest
                    WHERE doc_id = :doc_id
                    """
                ),
                {
                    "doc_id": doc_id,
                    "department": str(merged.get("department", "")),
                    "visibility_scope": str(merged.get("visibility_scope", "department")),
                    "owner_user_id": str(merged.get("owner_user_id", "")),
                    "status": str(merged.get("status", "active")),
                    "version": str(merged.get("version", "v1.0")),
                    "is_latest": is_latest_db,
                },
            )
        self._mirror_legacy_json_if_testing()
        return merged

    # === （三）检索安全审计表 retrieval_audit_logs ===

    def insert_audit_log(
        self,
        audit: AccessAuditLog,
        *,
        fallback_triggered: str = "",
        top_score: float = 0.0,
        latency_ms: float = 0.0,
    ) -> None:
        """把单次检索审计日志持久化写入关系型数据库 `retrieval_audit_logs`。"""
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO retrieval_audit_logs (
                        user_id, user_roles_json, client_ip, masked_query,
                        matched_doc_ids_json, blocked_doc_ids_json, deny_reason,
                        fallback_triggered, top_score, latency_ms, created_at
                    ) VALUES (
                        :user_id, :user_roles_json, :client_ip, :masked_query,
                        :matched_doc_ids_json, :blocked_doc_ids_json, :deny_reason,
                        :fallback_triggered, :top_score, :latency_ms, :created_at
                    )
                    """
                ),
                {
                    "user_id": audit.user_id,
                    "user_roles_json": json.dumps(audit.user_roles, ensure_ascii=False),
                    "client_ip": audit.client_ip,
                    "masked_query": audit.query,
                    "matched_doc_ids_json": json.dumps(audit.matched_doc_ids, ensure_ascii=False),
                    "blocked_doc_ids_json": json.dumps(audit.blocked_doc_ids, ensure_ascii=False),
                    "deny_reason": audit.deny_reason,
                    "fallback_triggered": fallback_triggered,
                    "top_score": float(top_score),
                    "latency_ms": float(latency_ms),
                    "created_at": audit.timestamp or datetime.now(timezone.utc).isoformat(),
                },
            )

    def list_audit_logs(self, *, limit: int = 50, user_id: str | None = None) -> list[dict[str, Any]]:
        """按时间倒序查询持久化检索审计记录。"""
        safe_limit = max(1, min(int(limit), 200))
        with self._engine.begin() as conn:
            if user_id:
                rows = conn.execute(
                    text(
                        "SELECT * FROM retrieval_audit_logs WHERE user_id = :user_id ORDER BY id DESC LIMIT :limit"
                    ),
                    {"user_id": user_id, "limit": safe_limit},
                ).mappings().all()
            else:
                rows = conn.execute(
                    text("SELECT * FROM retrieval_audit_logs ORDER BY id DESC LIMIT :limit"),
                    {"limit": safe_limit},
                ).mappings().all()

        results: list[dict[str, Any]] = []
        for r in rows:
            results.append(
                {
                    "id": int(r["id"]),
                    "user_id": str(r["user_id"]),
                    "user_roles": json.loads(str(r["user_roles_json"] or "[]")),
                    "client_ip": str(r["client_ip"] or ""),
                    "query": str(r["masked_query"] or ""),
                    "matched_doc_ids": json.loads(str(r["matched_doc_ids_json"] or "[]")),
                    "blocked_doc_ids": json.loads(str(r["blocked_doc_ids_json"] or "[]")),
                    "deny_reason": str(r["deny_reason"] or ""),
                    "fallback_triggered": str(r["fallback_triggered"] or ""),
                    "top_score": float(r["top_score"] or 0.0),
                    "latency_ms": float(r["latency_ms"] or 0.0),
                    "timestamp": str(r["created_at"]),
                }
            )
        return results

    # === （四）异步文档入库任务表 knowledge_ingestion_jobs ===

    def create_ingestion_job(
        self,
        *,
        job_id: str,
        filename: str,
        department: str,
        submitted_by: str,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        payload = {
            "job_id": job_id,
            "doc_id": "",
            "filename": filename,
            "department": department,
            "submitted_by": submitted_by,
            "status": "queued",
            "chunk_count": 0,
            "error_message": "",
            "created_at": now,
            "updated_at": now,
        }
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO knowledge_ingestion_jobs (
                        job_id, doc_id, filename, department, submitted_by,
                        status, chunk_count, error_message, created_at, updated_at
                    ) VALUES (
                        :job_id, :doc_id, :filename, :department, :submitted_by,
                        :status, :chunk_count, :error_message, :created_at, :updated_at
                    )
                    """
                ),
                payload,
            )
        return payload

    def update_ingestion_job(
        self,
        job_id: str,
        *,
        status: str,
        doc_id: str = "",
        chunk_count: int = 0,
        error_message: str = "",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE knowledge_ingestion_jobs
                    SET status = :status,
                        doc_id = :doc_id,
                        chunk_count = :chunk_count,
                        error_message = :error_message,
                        updated_at = :updated_at
                    WHERE job_id = :job_id
                    """
                ),
                {
                    "job_id": job_id,
                    "status": status,
                    "doc_id": doc_id,
                    "chunk_count": int(chunk_count),
                    "error_message": error_message[:1000],
                    "updated_at": now,
                },
            )

    def get_ingestion_job(self, job_id: str) -> dict[str, Any] | None:
        with self._engine.begin() as conn:
            row = conn.execute(
                text("SELECT * FROM knowledge_ingestion_jobs WHERE job_id = :job_id"),
                {"job_id": job_id},
            ).mappings().first()
        return dict(row) if row else None

    # === （五）内部转换与测试快照兼容辅助 ===

    @staticmethod
    def _row_to_doc_dict(row: dict[str, Any]) -> dict[str, Any]:
        try:
            base = json.loads(str(row.get("metadata_json") or "{}"))
        except Exception:
            base = {}
        try:
            project_ids = json.loads(str(row.get("project_ids_json") or "[]"))
        except Exception:
            project_ids = []

        base.update(
            {
                "doc_id": str(row["doc_id"]),
                "title": str(row.get("title") or row.get("source_file") or ""),
                "source_file": str(row["source_file"]),
                "filename": str(base.get("filename") or row["source_file"]),
                "department": str(row.get("department") or ""),
                "visibility_scope": str(row.get("visibility_scope") or "department"),
                "owner_user_id": str(row.get("owner_user_id") or ""),
                "project_ids": project_ids,
                "status": str(row.get("status") or "active"),
                "version": str(row.get("version") or "v1.0"),
                "is_latest": bool(row.get("is_latest", True)),
                "effective_at": str(row.get("effective_at") or ""),
                "expires_at": str(row.get("expires_at") or ""),
                "upload_time": str(row.get("upload_time") or ""),
                "checksum": str(row.get("checksum") or ""),
                "doc_type": str(row.get("doc_type") or "txt"),
                "chunk_count": int(row.get("chunk_count") or 0),
                "storage_path": str(row.get("storage_path") or ""),
            }
        )
        return base

    def _mirror_legacy_json_if_testing(self) -> None:
        """仅在单元测试模式（`TONGTONG_TESTING=1`）下将数据库当前状态单向镜像至 `knowledge_metadata_path`，
        兼容旧测试对临时目录文件快照的直接断言；生产与在线运行完全由关系型数据库驱动。"""
        if os.getenv("TONGTONG_TESTING") != "1":
            return
        try:
            path = self._settings.knowledge_metadata_path
            path.parent.mkdir(parents=True, exist_ok=True)
            docs = self.list_documents()
            path.write_text(json.dumps(docs, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass


@lru_cache
def get_knowledge_repository() -> KnowledgeRepository:
    """返回全局单例 KnowledgeRepository。"""
    return KnowledgeRepository()
