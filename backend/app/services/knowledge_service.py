"""知识库业务与治理服务（基于关系型数据库 PostgreSQL + Milvus 2.6 双存储驱动）。

核心职责：
1. 文档接入与检索管理：统一由 `KnowledgeRepository`（PostgreSQL 主存储）维护文档元数据与父子分块，消除旧版 `knowledge_metadata.json` 并发覆写风险；
2. 零窗口期权限与版本治理（Governance Closed-Loop）：
   `update_document_governance()` 严格执行：
   `① 标记 sync_pending（立即从检索可见集中摘除） → ② 数据库 + Milvus 向量库同步更新全部关联 chunk 镜像字段 → ③ 切换至目标终态（active / deprecated）`；
3. 大文档异步入库队列（Async Ingestion Jobs）：
   支持 `POST /api/knowledge/upload?async_mode=true` 创建持久化 `knowledge_ingestion_jobs` 记录并后台执行解析、父子切块与神经向量入库。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import uuid4

from langchain_community.document_loaders import UnstructuredFileLoader
from langchain_core.documents import Document

from app.core.config import BACKEND_ROOT, get_settings
from app.models.knowledge import DocumentStatus, VisibilityScope
from app.services.access_policy_service import (
    build_chunk_mirror_update,
    mark_document_sync_pending,
    needs_chunk_sync,
)
from app.services.knowledge_ingestion_service import DocumentParser, KnowledgeIngestionService
from app.services.knowledge_repository import get_knowledge_repository
from app.services.metadata_migration_service import migrate_document_metadata, needs_migration
from app.services.seed_data import SEED_DOCUMENTS
from app.vectorstore.milvus_client import get_knowledge_vectorstore

logger = logging.getLogger(__name__)


class KnowledgeService:
    """处理知识库文档上传、异步任务、权限版本治理、索引恢复与检索。"""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._repo = get_knowledge_repository()
        self._metadata_path = self._settings.knowledge_metadata_path
        self._migrate_legacy_json_to_db_once()
        self._ensure_seed_documents()
        self.ensure_index_ready()

    def ensure_index_ready(self) -> None:
        """轻量就绪检查：优先从关系库 `knowledge_chunks` 与既有 Milvus 集合快速恢复，仅在空库时执行构建。"""
        vs = get_knowledge_vectorstore()
        if vs._records:
            vs._try_attach_existing_milvus()
            return
        if vs.load_local_index_if_present():
            return
        self.rebuild_index()

    def _resolve_storage_path(self, item: dict[str, Any]) -> Path | None:
        """跨平台解析文档物理存储路径，自动修复相对路径与跨机器迁移遗留的绝对路径。

        修复背景：
        早期 `knowledge_metadata.json` 曾记录开发者宿主机绝对路径（如 `/Users/leila/.../seed_docs/xxx.txt`），
        在 Linux / GitHub Actions Ubuntu CI 或容器环境直接 `Path(storage_path).exists()` 会判定文件缺失导致跳过建索引。
        此处按优先级依次解析：原始路径 -> `BACKEND_ROOT` 相对路径 -> `knowledge_seed_dir` 同名文件 -> `upload_dir` 同名文件。
        """
        raw_storage = str(item.get("storage_path") or "").strip()
        candidates: list[Path] = []
        if raw_storage:
            raw_path = Path(raw_storage)
            candidates.append(raw_path)
            if not raw_path.is_absolute():
                candidates.append(BACKEND_ROOT / raw_path)
            if raw_path.name:
                candidates.append(self._settings.knowledge_seed_dir / raw_path.name)
                candidates.append(self._settings.upload_dir / raw_path.name)

        fallback_name = str(item.get("filename") or item.get("source_file") or "").strip()
        if fallback_name:
            safe_name = Path(fallback_name).name
            candidates.append(self._settings.knowledge_seed_dir / safe_name)
            candidates.append(self._settings.upload_dir / safe_name)

        for candidate in candidates:
            if candidate.exists() and candidate.is_file():
                return candidate
        return Path(raw_storage) if raw_storage else None

    def _migrate_legacy_json_to_db_once(self) -> None:
        """当数据库 `knowledge_documents` 为空且磁盘存在历史遗留 `knowledge_metadata.json` 时，执行一次性平滑迁移。"""
        if self._repo.count_documents() > 0:
            return
        if not self._metadata_path.exists():
            return
        try:
            raw_items = json.loads(self._metadata_path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(raw_items, list) or not raw_items:
            return

        for raw in raw_items:
            if not isinstance(raw, dict) or not raw.get("doc_id"):
                continue
            resolved_path = self._resolve_storage_path(raw)
            normalized_raw = dict(raw)
            if resolved_path is not None and resolved_path.exists():
                normalized_raw["storage_path"] = str(resolved_path)
            if needs_migration(normalized_raw):
                migrated = migrate_document_metadata(normalized_raw).model_dump(mode="json")
                migrated["filename"] = str(normalized_raw.get("filename") or migrated.get("source_file") or "")
                self._repo.upsert_document(migrated)
            else:
                self._repo.upsert_document(normalized_raw)

    def list_documents(self) -> list[dict[str, Any]]:
        """从关系型数据库返回完整文档清单。"""
        return self._repo.list_documents()

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        """按 doc_id 从关系型数据库读取单篇文档元数据。"""
        return self._repo.get_document(doc_id)

    def list_document_chunks(self, doc_id: str) -> list[dict[str, Any]]:
        """从关系型数据库读取指定文档的全部 Parent-Child 分块明细（供后台审查表格保护与父子切块质量）。"""
        chunks = self._repo.load_chunks(doc_id=doc_id)
        return [
            {
                "chunk_id": str(doc.metadata.get("chunk_id", "")),
                "doc_id": str(doc.metadata.get("doc_id", "")),
                "chunk_index": int(doc.metadata.get("chunk_index", 0)),
                "parent_id": str(doc.metadata.get("parent_id", "")),
                "child_content": doc.page_content,
                "parent_content": str(doc.metadata.get("parent_content", "") or doc.page_content),
                "section_path": str(doc.metadata.get("section_path", "")),
                "page_num": int(doc.metadata.get("page_num", 1)),
                "token_count": int(doc.metadata.get("token_count", 0)),
                "parent_token_count": int(doc.metadata.get("parent_token_count", 0)),
                "is_table_chunk": bool(doc.metadata.get("is_table_chunk", False)),
                "status": str(doc.metadata.get("status", "active")),
                "version": str(doc.metadata.get("version", "v1.0")),
                "is_latest": bool(doc.metadata.get("is_latest", True)),
                "visibility_scope": str(doc.metadata.get("visibility_scope", "department")),
                "department": str(doc.metadata.get("department", "")),
            }
            for doc in chunks
        ]

    def upload_document(
        self,
        filename: str,
        content: bytes,
        department: str,
        *,
        visibility_scope: VisibilityScope = VisibilityScope.DEPARTMENT,
        owner_user_id: str = "",
    ) -> dict[str, Any]:
        """同步上传并接入单篇知识文档（写入关系库与 Milvus/BM25 增量索引）。"""
        safe_name = Path(filename or "untitled.txt").name
        ingestion = KnowledgeIngestionService()
        result = ingestion.ingest(
            filename=safe_name,
            content=content,
            department=department,
            title=Path(safe_name).stem,
            visibility_scope=visibility_scope,
            owner_user_id=owner_user_id,
        )
        return {
            "doc_id": result.doc_id,
            "filename": safe_name,
            "chunk_count": result.chunk_count,
            "department": department,
            "indexed": result.status == DocumentStatus.ACTIVE.value,
        }

    def create_async_upload_job(
        self,
        *,
        filename: str,
        department: str,
        submitted_by: str,
    ) -> dict[str, Any]:
        """在数据库中创建排队态的异步文档入库任务，立即返回 job_id 供前端轮询。"""
        job_id = f"job-{uuid4().hex[:12]}"
        return self._repo.create_ingestion_job(
            job_id=job_id,
            filename=filename,
            department=department,
            submitted_by=submitted_by,
        )

    def execute_async_upload_job(
        self,
        *,
        job_id: str,
        filename: str,
        content: bytes,
        department: str,
        visibility_scope: VisibilityScope = VisibilityScope.DEPARTMENT,
        owner_user_id: str = "",
    ) -> None:
        """后台异步执行文档解析、Parent-Child 切块、关系库持久化与 Milvus 稠密向量索引。"""
        self._repo.update_ingestion_job(job_id, status="running")
        try:
            ingestion = KnowledgeIngestionService()
            result = ingestion.ingest(
                filename=filename,
                content=content,
                department=department,
                title=Path(filename).stem,
                visibility_scope=visibility_scope,
                owner_user_id=owner_user_id,
            )
            if result.status == DocumentStatus.ACTIVE.value:
                self._repo.update_ingestion_job(
                    job_id,
                    status="succeeded",
                    doc_id=result.doc_id,
                    chunk_count=result.chunk_count,
                )
            else:
                self._repo.update_ingestion_job(
                    job_id,
                    status="failed",
                    doc_id=result.doc_id,
                    chunk_count=result.chunk_count,
                    error_message=f"ingestion ended with status={result.status}",
                )
        except Exception as exc:
            logger.exception("异步文档入库任务失败（job_id=%s）：%s", job_id, exc)
            self._repo.update_ingestion_job(job_id, status="failed", error_message=str(exc))

    def get_ingestion_job(self, job_id: str) -> dict[str, Any] | None:
        return self._repo.get_ingestion_job(job_id)

    def update_document_governance(
        self,
        doc_id: str,
        *,
        visibility_scope: str | None = None,
        department: str | None = None,
        owner_user_id: str | None = None,
        status: str | None = None,
        version: str | None = None,
        is_latest: bool | None = None,
    ) -> dict[str, Any] | None:
        """零窗口期文档权限与版本治理变更闭环。

        完整落实 `access_policy_service` 定义的权限镜像同步协议：
        1. 若变更触及 ACL / 版本敏感字段（`needs_chunk_sync`），先将文档与数据库子块原子置为 `sync_pending`，
           使检索层（Milvus + BM25）在同步完成前立即阻断访问，杜绝“文档已收紧权限但旧 chunk 仍可被搜出”的窗口漏洞；
        2. 同步刷新向量库（Milvus 动态标量字段 + 内存倒排 BM25）关联子块镜像；
        3. 最后原子切换至目标 `status`（如 `active` 或 `deprecated`）。
        """
        current = self._repo.get_document(doc_id)
        if current is None:
            return None

        requested: dict[str, Any] = {}
        if visibility_scope is not None:
            requested["visibility_scope"] = visibility_scope
        if department is not None:
            requested["department"] = department
        if owner_user_id is not None:
            requested["owner_user_id"] = owner_user_id
        if status is not None:
            requested["status"] = status
        if version is not None:
            requested["version"] = version
        if is_latest is not None:
            requested["is_latest"] = is_latest

        changed_fields = {k for k, v in requested.items() if current.get(k) != v}
        if not changed_fields:
            return current

        target_doc = dict(current)
        target_doc.update(requested)
        vs = get_knowledge_vectorstore()

        if needs_chunk_sync(current, changed_fields):
            # 第一阶段：先打 sync_pending 中间保护态，关闭检索可见性窗口
            pending_doc = mark_document_sync_pending(target_doc)
            pending_mirror = build_chunk_mirror_update(pending_doc)
            self._repo.update_document_and_chunk_mirrors(doc_id, pending_mirror)
            vs.sync_document_chunk_mirrors(doc_id, pending_mirror)

        # 第二阶段：生成最终镜像字段，同步更新关系库与 Milvus/BM25 向量层，并发布终态
        final_mirror = build_chunk_mirror_update(target_doc)
        updated_doc = self._repo.update_document_and_chunk_mirrors(doc_id, final_mirror)
        vs.sync_document_chunk_mirrors(doc_id, final_mirror)
        return updated_doc

    def delete_document(self, doc_id: str) -> bool:
        """删除文档元数据、数据库分块、原始文件与向量索引（按 doc_id 增量清理）。"""
        deleted = self._repo.delete_document(doc_id)
        if not deleted:
            return False
        for file_path in self._settings.upload_dir.glob(f"{doc_id}-*"):
            file_path.unlink(missing_ok=True)
        get_knowledge_vectorstore().remove_document_chunks(doc_id)
        return True

    def search(
        self,
        query: str,
        *,
        department: str | None = None,
        doc_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """执行检索（兼容旧调用签名，将 department/doc_type 转换为统一 AccessPolicy）。"""
        from app.models.knowledge_retrieval import AccessPolicy

        milvus_filter_parts = [
            f'status == "{DocumentStatus.ACTIVE.value}"',
            "is_latest == true",
        ]
        if department:
            milvus_filter_parts.append(f'department == "{department}"')
        if doc_type:
            milvus_filter_parts.append(f'doc_type == "{doc_type}"')

        access_policy = AccessPolicy(
            allowed_departments=[department] if department else [],
            milvus_filter=" and ".join(milvus_filter_parts),
        )

        return get_knowledge_vectorstore().search(
            query,
            access_policy=access_policy,
            top_k=self._settings.knowledge_top_k,
        )

    def rebuild_index(self) -> None:
        """根据数据库中全部登记文档重新解析并重建关系库分块与 Milvus 索引。"""
        documents: list[Document] = []
        for item in self.list_documents():
            file_path = self._resolve_storage_path(item)
            if file_path is None or not file_path.exists():
                continue
            documents.extend(
                self._load_and_split(
                    file_path=file_path,
                    doc_id=str(item["doc_id"]),
                    department=str(item["department"]),
                    doc_type=str(item["doc_type"]),
                    upload_time=str(item["upload_time"]),
                    visibility_scope=str(item.get("visibility_scope", VisibilityScope.DEPARTMENT.value)),
                    owner_user_id=str(item.get("owner_user_id", "")),
                    status=str(item.get("status", DocumentStatus.ACTIVE.value)),
                    version=str(item.get("version", "v1.0")),
                    is_latest=bool(item.get("is_latest", True)),
                )
            )
        get_knowledge_vectorstore().index_documents(documents)

    def _ensure_seed_documents(self) -> None:
        if self._repo.count_documents() > 0:
            return
        for seed in SEED_DOCUMENTS:
            path = self._settings.knowledge_seed_dir / str(seed["filename"])
            if not path.exists():
                path.write_text(str(seed["content"]), encoding="utf-8")
            self._register_document(
                file_path=path,
                doc_id=f"seed-{uuid4().hex[:10]}",
                department=str(seed["department"]),
                doc_type="txt",
                visibility_scope=VisibilityScope.DEPARTMENT.value,
            )

    def _register_document(
        self,
        *,
        file_path: Path,
        doc_id: str,
        department: str,
        doc_type: str,
        visibility_scope: str = VisibilityScope.DEPARTMENT.value,
        owner_user_id: str = "",
    ) -> int:
        upload_time = datetime.now(timezone.utc).isoformat()
        chunks = self._load_and_split(
            file_path=file_path,
            doc_id=doc_id,
            department=department,
            doc_type=doc_type,
            upload_time=upload_time,
            visibility_scope=visibility_scope,
            owner_user_id=owner_user_id,
        )
        self._repo.upsert_document(
            {
                "doc_id": doc_id,
                "title": file_path.stem,
                "source_file": file_path.name,
                "filename": file_path.name,
                "department": department,
                "doc_type": doc_type,
                "upload_time": upload_time,
                "chunk_count": len(chunks),
                "storage_path": str(file_path),
                "visibility_scope": visibility_scope,
                "owner_user_id": owner_user_id,
                "status": "active",
                "version": "v1.0",
                "is_latest": True,
                "effective_at": upload_time,
            }
        )
        return len(chunks)

    def _load_and_split(
        self,
        *,
        file_path: Path,
        doc_id: str,
        department: str,
        doc_type: str,
        upload_time: str,
        visibility_scope: str = VisibilityScope.DEPARTMENT.value,
        owner_user_id: str = "",
        status: str = "active",
        version: str = "v1.0",
        is_latest: bool = True,
    ) -> list[Document]:
        """统一复用 DocumentParser（Parent-Child 父子切块 + 跨块表格表头保留）；兼容单测虚拟路径 mock。"""
        parser = DocumentParser()
        if file_path.exists():
            raw_documents, section_paths = parser.parse(file_path, doc_type)
        else:
            raw_documents = UnstructuredFileLoader(str(file_path)).load()
            section_paths = [None for _ in raw_documents]
        strategy = parser._resolver.resolve(doc_type, file_path.stem)
        return parser.split(
            raw_documents,
            section_paths,
            doc_id=doc_id,
            file_path=file_path,
            department=department,
            doc_type=doc_type,
            upload_time=upload_time,
            chunking_strategy=strategy,
            visibility_scope=visibility_scope,
            owner_user_id=owner_user_id,
            status=status,
            version=version,
            is_latest=is_latest,
        )


@lru_cache
def get_knowledge_service() -> KnowledgeService:
    return KnowledgeService()


def get_knowledge_module_snapshot() -> dict[str, str]:
    repo = get_knowledge_repository()
    vs = get_knowledge_vectorstore()
    vec_mode = "Milvus 2.6 HNSW" if vs._milvus is not None else "Okapi BM25"
    return {
        "name": "企业知识库检索",
        "status": "已启用",
        "highlight": f"PostgreSQL({repo.backend_name}) + {vec_mode} + Parent-Child 表格保护混合检索",
        "capability": "支持真实 PDF/MD/DOCX 解析、四级 ACL 零窗口同步、审计入库与异步队列",
    }
