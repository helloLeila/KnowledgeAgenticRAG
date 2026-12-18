"""真实公开文档解析、manifest 接入、版本隔离与 ACL 零泄露端到端测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.core.security import CurrentUser
from app.services.access_policy_service import resolve_access_policy
from app.services.knowledge_ingestion_service import DocumentParser, KnowledgeIngestionService
from app.vectorstore.milvus_client import get_knowledge_vectorstore

REAL_DOCS_DIR = Path(__file__).resolve().parents[1] / "data" / "real_docs"
MANIFEST_PATH = REAL_DOCS_DIR / "manifest.json"


@pytest.fixture
def isolated_real_doc_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings = get_settings()
    metadata_path = tmp_path / "knowledge_metadata.json"
    index_dir = tmp_path / "index"
    index_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "knowledge_metadata_path", metadata_path)
    monkeypatch.setattr(settings, "knowledge_index_dir", index_dir)
    get_knowledge_vectorstore.cache_clear()
    yield metadata_path, index_dir
    get_knowledge_vectorstore.cache_clear()


@pytest.mark.skipif(not MANIFEST_PATH.exists(), reason="real_docs manifest not downloaded")
class TestRealDocumentPipeline:
    def test_markdown_parser_extracts_section_hierarchy(self) -> None:
        parser = DocumentParser()
        sample_md = REAL_DOCS_DIR / "laws" / "劳动法_2018.md"
        raw_docs, section_paths = parser.parse(sample_md, "md")
        assert len(raw_docs) > 5
        assert any(sp and "章" in sp for sp in section_paths)

    def test_pdf_parser_preserves_real_page_numbers(self) -> None:
        parser = DocumentParser()
        sample_pdf = REAL_DOCS_DIR / "pdfs" / "ULTABEAUTY_2023Q4_EARNINGS.pdf"
        raw_docs, _ = parser.parse(sample_pdf, "pdf")
        pages = [doc.metadata.get("page_num") for doc in raw_docs]
        assert len(pages) >= 5
        assert pages[0] == 1
        assert max(pages) >= 5

    def test_manifest_ingestion_is_idempotent_and_stamps_acl_metadata(self, isolated_real_doc_env) -> None:
        metadata_path, index_dir = isolated_real_doc_env
        service = KnowledgeIngestionService()

        first = service.ingest_from_manifest(MANIFEST_PATH, persist_index=True)
        assert first["failed_docs"] == []
        assert first["indexed_docs"] == 20
        assert first["ingested_docs"] == 20
        assert first["total_chunks"] > 300

        # 重复运行应完全幂等，不产生重复文档
        second = service.ingest_from_manifest(MANIFEST_PATH, persist_index=True)
        assert second["ingested_docs"] == 0
        assert second["skipped_unchanged_docs"] == 20
        saved_meta = json.loads(metadata_path.read_text(encoding="utf-8"))
        assert len(saved_meta) == 20

        # 验证本地索引中的 chunk 已写入完整 ACL 与版本字段
        chunks = json.loads((index_dir / "local_index.json").read_text(encoding="utf-8"))
        assert len(chunks) == first["total_chunks"]
        sample_meta = chunks[0]["metadata"]
        for key in ("doc_id", "chunk_id", "visibility_scope", "status", "is_latest", "page_num"):
            assert key in sample_meta

    def test_acl_zero_leak_and_version_isolation_on_real_docs(self, isolated_real_doc_env) -> None:
        metadata_path, _ = isolated_real_doc_env
        service = KnowledgeIngestionService()
        service.ingest_from_manifest(MANIFEST_PATH, persist_index=True)
        all_docs = json.loads(metadata_path.read_text(encoding="utf-8"))
        vs = get_knowledge_vectorstore()

        eng_user = CurrentUser(sub="u_eng_01", username="eng1", name="张工", role="employee", department="Engineering")
        fin_user = CurrentUser(sub="u_fin_01", username="fin1", name="李财", role="employee", department="Finance")
        it_user = CurrentUser(sub="u_it_01", username="it1", name="王维", role="employee", department="IT")
        owner_user = CurrentUser(sub="u_hr_01", username="hr1", name="赵人事", role="hr_admin", department="HR")

        # 1. Engineering 员工不得越权看到 Finance 的真实 PDF 财报
        eng_policy = resolve_access_policy(eng_user, all_documents=all_docs)
        eng_pdf_hits = vs.search("Ulta Beauty Fourth Quarter Net Sales Comparable Sales", access_policy=eng_policy, top_k=5)
        assert all(item["doc_id"] != "pdf-ultabeauty-2023q4" for item in eng_pdf_hits)

        # 2. Finance 员工可以命中真实 PDF 财报
        fin_policy = resolve_access_policy(fin_user, all_documents=all_docs)
        fin_pdf_hits = vs.search("Ulta Beauty Fourth Quarter Net Sales Comparable Sales", access_policy=fin_policy, top_k=5)
        assert any(item["doc_id"] == "pdf-ultabeauty-2023q4" for item in fin_pdf_hits)

        # 3. IT 员工检索网络安全法时，默认只返回 2025 最新版，绝不返回 2016 deprecated 旧版
        it_policy = resolve_access_policy(it_user, all_documents=all_docs)
        csl_hits = vs.search("网络安全法 关键信息基础设施运营者 国家安全审查", access_policy=it_policy, top_k=5)
        hit_ids = [item["doc_id"] for item in csl_hits]
        assert "law-csl-2025" in hit_ids
        assert "law-csl-2016" not in hit_ids

        # 4. 非 owner 普通员工无法看到 private《公司法》，owner/管理员可见
        eng_private_hits = vs.search("公司法 有限责任公司 股东出资期限 五年内缴足", access_policy=eng_policy, top_k=5)
        assert all(item["doc_id"] != "law-company-2023-private" for item in eng_private_hits)

        owner_policy = resolve_access_policy(owner_user, all_documents=all_docs)
        owner_private_hits = vs.search("公司法 有限责任公司 股东出资期限 五年内缴足", access_policy=owner_policy, top_k=5)
        assert any(item["doc_id"] == "law-company-2023-private" for item in owner_private_hits)
