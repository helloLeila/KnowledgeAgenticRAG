#!/usr/bin/env python3
"""将 20 份真实公开法规与 SEC 财报 PDF 正式入库至真实 PostgreSQL 与 Milvus 2.6 向量数据库。

默认（`--target default`）直接写入在线 PostgreSQL（`employees`、`payroll_records`、`knowledge_documents`、`knowledge_chunks`）
与在线 Milvus 2.6 HNSW 集合（`enterprise_knowledge`，使用 384 维多语种 ONNX 稠密语义向量）；
如需在独立沙箱复跑，可传 `--target isolated`。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import get_settings
from app.core.database import seed_business_database, seed_postgres_business_database
from app.services.knowledge_ingestion_service import KnowledgeIngestionService
from app.services.knowledge_repository import get_knowledge_repository
from app.vectorstore.milvus_client import get_knowledge_vectorstore

DEFAULT_MANIFEST = BACKEND_ROOT / "data" / "real_docs" / "manifest.json"
DEFAULT_ISOLATED_DIR = BACKEND_ROOT / "data" / "real_docs_index"


def run_ingest(
    manifest_path: Path = DEFAULT_MANIFEST,
    *,
    target: str = "default",
    isolated_dir: Path = DEFAULT_ISOLATED_DIR,
    force: bool = False,
) -> dict:
    settings = get_settings()
    if target == "isolated":
        isolated_dir.mkdir(parents=True, exist_ok=True)
        index_dir = isolated_dir / "index"
        index_dir.mkdir(parents=True, exist_ok=True)
        settings.business_db_backend = "sqlite"
        settings.business_db_path = isolated_dir / "isolated_knowledge.db"
        settings.knowledge_metadata_path = isolated_dir / "knowledge_metadata.json"
        settings.knowledge_index_dir = index_dir
        get_knowledge_repository.cache_clear()
        get_knowledge_vectorstore.cache_clear()
        seed_business_database()
    else:
        try:
            seed_postgres_business_database()
        except Exception:
            seed_business_database()

    service = KnowledgeIngestionService()
    stats = service.ingest_from_manifest(manifest_path, persist_index=True, force=force)

    repo = get_knowledge_repository()
    vs = get_knowledge_vectorstore()
    milvus_entities = 0
    if vs._milvus is not None and getattr(vs._milvus, "col", None) is not None:
        try:
            vs._milvus.col.flush()  # type: ignore[union-attr]
            milvus_entities = int(vs._milvus.col.num_entities)  # type: ignore[union-attr]
        except Exception:
            pass

    stats["target"] = target
    stats["db_documents_count"] = repo.count_documents()
    stats["db_chunks_count"] = repo.count_chunks()
    stats["milvus_entities_count"] = milvus_entities
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="将真实文档 manifest 接入 PostgreSQL 与 Milvus 2.6")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument(
        "--target",
        choices=("default", "isolated"),
        default="default",
        help="default 写入真实 PostgreSQL 与 Milvus；isolated 写入独立沙箱库",
    )
    parser.add_argument("--isolated-dir", type=Path, default=DEFAULT_ISOLATED_DIR)
    parser.add_argument("--force", action="store_true", help="忽略 checksum 缓存强制重新写入")
    args = parser.parse_args()

    stats = run_ingest(
        args.manifest,
        target=args.target,
        isolated_dir=args.isolated_dir,
        force=args.force,
    )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    if stats["failed_docs"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
