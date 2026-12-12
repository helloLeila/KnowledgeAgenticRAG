"""知识库服务测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from langchain_core.documents import Document

from app.core.config import get_settings
from app.models.knowledge import DocumentStatus, VisibilityScope
from app.services.knowledge_service import KnowledgeService
import app.services.knowledge_service as knowledge_service_module


@pytest.fixture
def temp_knowledge_metadata(tmp_path, monkeypatch):
    """提供隔离的 metadata 文件。"""
    metadata_path = tmp_path / "knowledge_metadata.json"
    monkeypatch.setattr(
        get_settings(), "knowledge_metadata_path", metadata_path
    )
    return metadata_path


def test_migration_on_init(temp_knowledge_metadata: Path) -> None:
    """初始化时应自动迁移旧 metadata。"""
    old_data = [
        {
            "doc_id": "doc-old-1",
            "filename": "old.pdf",
            "department": "HR",
            "upload_time": "2024-01-01T00:00:00",
        }
    ]
    temp_knowledge_metadata.write_text(
        json.dumps(old_data, ensure_ascii=False), encoding="utf-8"
    )

    service = KnowledgeService()
    docs = service.list_documents()

    assert len(docs) == 1
    migrated = docs[0]
    assert migrated["doc_id"] == "doc-old-1"
    assert migrated.get("version") == "v1.0"
    assert migrated.get("visibility_scope") == VisibilityScope.DEPARTMENT.value
    assert migrated.get("status") == DocumentStatus.ACTIVE.value
    assert migrated.get("is_latest") is True


def test_indexed_chunks_keep_department_visibility(monkeypatch, tmp_path: Path) -> None:
    """部门文档切分后仍应保留部门 ACL 元数据。"""
    class FakeLoader:
        def __init__(self, _file_path: str) -> None:
            pass

        def load(self) -> list[Document]:
            return [Document(page_content="部门内制度内容")]

    monkeypatch.setattr(knowledge_service_module, "UnstructuredFileLoader", FakeLoader)
    service = KnowledgeService.__new__(KnowledgeService)

    chunks = service._load_and_split(
        file_path=tmp_path / "policy.txt",
        doc_id="doc-finance",
        department="Finance",
        doc_type="txt",
        upload_time="2026-01-01T00:00:00+00:00",
    )

    assert chunks[0].metadata["visibility_scope"] == VisibilityScope.DEPARTMENT.value
    assert chunks[0].metadata["department"] == "Finance"
