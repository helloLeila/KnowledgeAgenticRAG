#!/usr/bin/env python3
"""把本地 JSON 索引同步到 Milvus。

这个脚本只负责本地开发/恢复数据，不走 langchain-milvus 的建表路径。
原因是当前依赖组合里 langchain-milvus 0.3.x 会混用 MilvusClient 和旧 ORM
Collection API，容易触发 alias/partition 兼容问题；这里直接使用 pymilvus
原生 MilvusClient 完成预检、建表、写入和验证。

运行方式：
    make sync-milvus
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent.parent / "backend"))

from langchain_core.documents import Document
from pymilvus import DataType, MilvusClient

from app.core.config import get_settings
from app.core.llm import get_embeddings_model

PROXY_ENV_KEYS = (
    "ALL_PROXY",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "all_proxy",
    "http_proxy",
    "https_proxy",
)


def _clear_proxy_env() -> None:
    """清理代理变量，避免 DashScope embedding 请求误走 SOCKS 代理。"""
    for key in PROXY_ENV_KEYS:
        os.environ.pop(key, None)
    os.environ["NO_PROXY"] = "dashscope.aliyuncs.com,.aliyuncs.com,localhost,127.0.0.1"


def _milvus_uri(settings: Any) -> str:
    scheme = "https" if settings.milvus_secure else "http"
    return f"{scheme}://{settings.milvus_host}:{settings.milvus_port}"


def _load_local_documents() -> list[Document]:
    settings = get_settings()
    index_path = Path(settings.knowledge_index_dir) / "local_index.json"
    if not index_path.exists():
        raise FileNotFoundError(f"本地索引不存在: {index_path}")

    raw_docs = json.loads(index_path.read_text(encoding="utf-8"))
    documents = [
        Document(page_content=item["page_content"], metadata=item["metadata"])
        for item in raw_docs
    ]
    if not documents:
        raise RuntimeError(f"本地索引为空: {index_path}")
    return documents


def _embed_documents(documents: list[Document]) -> list[list[float]]:
    embeddings = get_embeddings_model()
    if embeddings is None:
        raise RuntimeError("未配置可用的 Embedding 模型，请检查 OPENAI_EMBEDDING_MODEL 和 OPENAI_API_KEY")

    print("生成 Embedding...")
    vectors = embeddings.embed_documents([doc.page_content for doc in documents])
    if len(vectors) != len(documents):
        raise RuntimeError(f"Embedding 数量不匹配: docs={len(documents)}, vectors={len(vectors)}")
    if not vectors or not vectors[0]:
        raise RuntimeError("Embedding 返回为空")
    return vectors


def _connect_milvus() -> MilvusClient:
    settings = get_settings()
    uri = _milvus_uri(settings)
    print(f"连接 Milvus: {uri}")
    client = MilvusClient(uri=uri, timeout=30)
    print(f"Milvus server version: {client.get_server_version()}")
    return client


def _build_vector_index_params(client: MilvusClient):
    index_params = client.prepare_index_params()
    index_params.add_index(
        field_name="vector",
        index_type="HNSW",
        metric_type="COSINE",
        params={"M": 16, "efConstruction": 200},
    )
    return index_params


def _ensure_collection(client: MilvusClient, dimension: int) -> None:
    settings = get_settings()
    name = settings.milvus_collection_name

    if client.has_collection(name):
        print(f"重建已有 collection: {name}")
        client.drop_collection(name, timeout=30)

    print(f"创建 collection: {name} (dim={dimension})")
    schema = client.create_schema(
        auto_id=True,
        enable_dynamic_field=True,
        description="ruirui enterprise knowledge",
    )
    schema.add_field("pk", DataType.INT64, is_primary=True, auto_id=True)
    schema.add_field("vector", DataType.FLOAT_VECTOR, dim=dimension)
    schema.add_field("content", DataType.VARCHAR, max_length=65_535)
    schema.add_field("metadata", DataType.JSON)

    client.create_collection(
        collection_name=name,
        schema=schema,
        index_params=_build_vector_index_params(client),
        consistency_level="Session",
        timeout=30,
    )
    client.load_collection(name)


def _rows_from_documents(documents: list[Document], vectors: list[list[float]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for doc, vector in zip(documents, vectors, strict=True):
        metadata = dict(doc.metadata)
        rows.append(
            {
                "vector": vector,
                "content": doc.page_content,
                "metadata": metadata,
            }
        )
    return rows


def _insert_rows(client: MilvusClient, rows: list[dict[str, Any]]) -> int:
    settings = get_settings()
    result = client.insert(collection_name=settings.milvus_collection_name, data=rows, timeout=30)
    inserted = int(result.get("insert_count", 0))
    client.flush(collection_name=settings.milvus_collection_name, timeout=30)
    client.load_collection(settings.milvus_collection_name, timeout=30)
    return inserted


def main() -> int:
    try:
        _clear_proxy_env()
        settings = get_settings()
        documents = _load_local_documents()
        print(f"从本地索引加载了 {len(documents)} 条文档")

        vectors = _embed_documents(documents)
        client = _connect_milvus()
        _ensure_collection(client, dimension=len(vectors[0]))

        rows = _rows_from_documents(documents, vectors)
        inserted = _insert_rows(client, rows)
        if inserted != len(rows):
            raise RuntimeError(f"插入数量不匹配: expected={len(rows)}, inserted={inserted}")

        print(f"同步完成，Milvus collection '{settings.milvus_collection_name}' 已写入 {inserted} 条")
        return 0
    except Exception as exc:
        print(f"同步失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
