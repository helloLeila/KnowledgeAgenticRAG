#!/usr/bin/env python3
"""按 manifest.json 接入真实公开文档并构建检索索引。

默认写入隔离目录 `backend/data/real_docs_index/`，不覆盖现有 `knowledge_metadata.json`；
如需写入应用默认知识库，显式传 `--target default`。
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
from app.services.knowledge_ingestion_service import KnowledgeIngestionService
from app.vectorstore.milvus_client import get_knowledge_vectorstore

DEFAULT_MANIFEST = BACKEND_ROOT / "data" / "real_docs" / "manifest.json"
DEFAULT_ISOLATED_DIR = BACKEND_ROOT / "data" / "real_docs_index"


def run_ingest(
    manifest_path: Path = DEFAULT_MANIFEST,
    *,
    target: str = "isolated",
    isolated_dir: Path = DEFAULT_ISOLATED_DIR,
    force: bool = False,
) -> dict:
    settings = get_settings()
    if target == "isolated":
        isolated_dir.mkdir(parents=True, exist_ok=True)
        index_dir = isolated_dir / "index"
        index_dir.mkdir(parents=True, exist_ok=True)
        settings.knowledge_metadata_path = isolated_dir / "knowledge_metadata.json"
        settings.knowledge_index_dir = index_dir
        get_knowledge_vectorstore.cache_clear()

    service = KnowledgeIngestionService()
    stats = service.ingest_from_manifest(manifest_path, persist_index=True, force=force)
    stats["target"] = target
    stats["metadata_path"] = str(settings.knowledge_metadata_path)
    stats["index_path"] = str(Path(settings.knowledge_index_dir) / "local_index.json")
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="将真实文档 manifest 接入 KnowledgeAgenticRAG 索引")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument(
        "--target",
        choices=("isolated", "default"),
        default="isolated",
        help="isolated 写入独立目录不覆盖旧数据；default 写入应用默认 metadata 与索引",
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
