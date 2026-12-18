"""知识库服务。"""

from __future__ import annotations

import json
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from langchain_community.document_loaders import UnstructuredFileLoader
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.core.config import get_settings
from app.models.knowledge import VisibilityScope
from app.services.knowledge_ingestion_service import DocumentParser, KnowledgeIngestionService
from app.services.metadata_migration_service import migrate_document_metadata, needs_migration
from app.services.seed_data import SEED_DOCUMENTS
from app.vectorstore.milvus_client import get_knowledge_vectorstore


class KnowledgeService:
    """处理文档上传、索引与检索。"""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._metadata_path = self._settings.knowledge_metadata_path
        self._metadata_path.parent.mkdir(parents=True, exist_ok=True)
        if not self._metadata_path.exists():
            self._metadata_path.write_text("[]", encoding="utf-8")
        self._migrate_metadata_if_needed()
        self._ensure_seed_documents()
        self.ensure_index_ready()

    def ensure_index_ready(self) -> None:
        """轻量就绪检查：优先从已持久化的本地索引毫秒级恢复，仅在无索引时才执行全量构建。"""
        vs = get_knowledge_vectorstore()
        if vs._records:
            return
        if vs.load_local_index_if_present():
            return
        self.rebuild_index()

    def _migrate_metadata_if_needed(self) -> None:
        """启动时自动迁移旧 metadata。"""
        raw_items = json.loads(self._metadata_path.read_text(encoding="utf-8"))
        migrated = False
        new_items: list[dict[str, object]] = []
        for raw in raw_items:
            if needs_migration(raw):
                doc = migrate_document_metadata(raw)
                new_items.append(doc.model_dump(mode="json"))
                migrated = True
            else:
                new_items.append(raw)
        if migrated:
            self._metadata_path.write_text(
                json.dumps(new_items, ensure_ascii=False, indent=2), encoding="utf-8"
            )

    def list_documents(self) -> list[dict[str, object]]:
        """返回文档清单。"""
        return json.loads(self._metadata_path.read_text(encoding="utf-8"))

    def upload_document(self, filename: str, content: bytes, department: str) -> dict[str, object]:
        """统一委托给 KnowledgeIngestionService（512/128 策略 + checksum + 按 doc_id 增量索引），消除旧双轨实现。"""
        safe_name = Path(filename or "untitled.txt").name
        ingestion = KnowledgeIngestionService()
        result = ingestion.ingest(
            filename=safe_name,
            content=content,
            department=department,
            title=Path(safe_name).stem,
            visibility_scope=VisibilityScope.DEPARTMENT,
        )
        return {
            "doc_id": result.doc_id,
            "filename": safe_name,
            "chunk_count": result.chunk_count,
            "department": department,
            "indexed": result.status == "active",
        }

    def delete_document(self, doc_id: str) -> bool:
        """删除文档元数据与原始文件，并按 doc_id 增量清理向量索引（不再触发 O(N) 全库重建）。"""
        metadata = self.list_documents()
        remaining = [item for item in metadata if item["doc_id"] != doc_id]
        deleted = len(remaining) != len(metadata)
        if not deleted:
            return False
        self._metadata_path.write_text(json.dumps(remaining, ensure_ascii=False, indent=2), encoding="utf-8")
        for file_path in self._settings.upload_dir.glob(f"{doc_id}-*"):
            file_path.unlink(missing_ok=True)
        get_knowledge_vectorstore().remove_document_chunks(doc_id)
        return True

    def search(self, query: str, *, department: str | None = None, doc_type: str | None = None) -> list[dict[str, object]]:
        """执行检索（兼容旧接口，将 department/doc_type 转换为 AccessPolicy）。"""
        from app.models.knowledge_retrieval import AccessPolicy
        from app.models.knowledge import DocumentStatus, VisibilityScope

        # 构造简单的 ACL 过滤表达式
        milvus_filter_parts = [
            f'status == "{DocumentStatus.ACTIVE.value}"',
            "is_latest == true"
        ]
        if department:
            milvus_filter_parts.append(f'department == "{department}"')
        if doc_type:
            milvus_filter_parts.append(f'doc_type == "{doc_type}"')

        access_policy = AccessPolicy(
            allowed_departments=[department] if department else [],
            milvus_filter=" and ".join(milvus_filter_parts)
        )

        return get_knowledge_vectorstore().search(
            query,
            access_policy=access_policy,
            top_k=self._settings.knowledge_top_k,
        )

    def rebuild_index(self) -> None:
        """重建索引。"""
        documents: list[Document] = []
        for item in self.list_documents():
            storage_path = item.get("storage_path")
            if not storage_path:
                continue
            file_path = Path(storage_path)
            if not file_path.exists():
                continue
            documents.extend(
                self._load_and_split(
                    file_path=file_path,
                    doc_id=str(item["doc_id"]),
                    department=str(item["department"]),
                    doc_type=str(item["doc_type"]),
                    upload_time=str(item["upload_time"]),
                    visibility_scope=str(
                        item.get("visibility_scope", VisibilityScope.DEPARTMENT.value)
                    ),
                    owner_user_id=str(item.get("owner_user_id", "")),
                )
            )
        get_knowledge_vectorstore().index_documents(documents)

    def _ensure_seed_documents(self) -> None:
        metadata = self.list_documents()
        if metadata:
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
        metadata = self.list_documents()
        upload_time = datetime.utcnow().isoformat()
        chunk_count = len(
            self._load_and_split(
                file_path=file_path,
                doc_id=doc_id,
                department=department,
                doc_type=doc_type,
                upload_time=upload_time,
                visibility_scope=visibility_scope,
                owner_user_id=owner_user_id,
            )
        )
        metadata.append(
            {
                "doc_id": doc_id,
                "filename": file_path.name,
                "department": department,
                "doc_type": doc_type,
                "upload_time": upload_time,
                "chunk_count": chunk_count,
                "storage_path": str(file_path),
                "visibility_scope": visibility_scope,
                "owner_user_id": owner_user_id,
                "status": "active",
                "version": "v1.0",
                "is_latest": True,
                "effective_at": upload_time,
            }
        )
        self._metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        return chunk_count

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
    ) -> list[Document]:
        """统一复用 DocumentParser（512/128 规范切分 + Markdown/PDF 原生页码与标题提取）；若单测传入虚拟路径并 monkeypatch UnstructuredFileLoader，自动兼容。"""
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
            status="active",
            is_latest=True,
        )


@lru_cache
def get_knowledge_service() -> KnowledgeService:
    return KnowledgeService()


def get_knowledge_module_snapshot() -> dict[str, str]:
    return {
        "name": "企业知识库检索",
        "status": "已启用",
        "highlight": "支持文档上传、分块、检索与引用溯源",
        "capability": "支持 PDF、DOCX、TXT 解析与部门维度过滤",
    }
