"""系统级健康检查与真实数据库/向量库深度就绪探针路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.agents.office_assistant_graph import _active_checkpointer_name, build_graph_blueprint
from app.core.config import get_settings
from app.core.llm import get_embeddings_model
from app.models.common import HealthResponse, ModuleCard, ProjectOverviewResponse
from app.services.business_db_service import get_business_database_service
from app.services.knowledge_repository import get_knowledge_repository
from app.services.knowledge_service import get_knowledge_module_snapshot
from app.services.payroll_service import get_payroll_module_snapshot
from app.services.personal_info_service import get_personal_module_snapshot
from app.services.redis_service import get_redis_service
from app.services.travel_service import get_travel_module_snapshot
from app.vectorstore.milvus_client import get_knowledge_vectorstore

router = APIRouter()


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """返回轻量存活状态（Liveness Probe）。"""
    return HealthResponse(
        status="ok",
        project="企业智能办公助手",
        version=get_settings().app_version,
    )


@router.get("/health/ready")
async def readiness_probe() -> dict[str, Any]:
    """深度基础设施就绪探针（Readiness Probe）：实测 PostgreSQL、Redis、Milvus 2.6、Checkpointer 与 Embedding 状态。"""
    settings = get_settings()
    repo = get_knowledge_repository()
    biz_db = get_business_database_service()
    vs = get_knowledge_vectorstore()
    vs._try_attach_existing_milvus()

    # 1. Redis 真实连通性探测
    redis_ok = False
    try:
        redis_svc = get_redis_service()
        if redis_svc._client is not None:
            redis_ok = bool(await redis_svc._client.ping())
    except Exception:
        redis_ok = False

    # 2. Milvus 真实集合与实体数探测
    milvus_connected = vs._milvus is not None and getattr(vs._milvus, "col", None) is not None
    milvus_entities = 0
    if milvus_connected:
        try:
            vs._milvus.col.flush()  # type: ignore[union-attr]
            milvus_entities = int(vs._milvus.col.num_entities)  # type: ignore[union-attr]
        except Exception:
            pass

    emb = get_embeddings_model()
    emb_name = type(emb).__name__ if emb is not None else "none"

    return {
        "status": "ready",
        "project": settings.app_name,
        "version": settings.app_version,
        "components": {
            "business_db_backend": biz_db.backend_name,
            "knowledge_relational_backend": repo.backend_name,
            "knowledge_documents_count": repo.count_documents(),
            "knowledge_chunks_count": repo.count_chunks(),
            "milvus_connected": milvus_connected,
            "milvus_collection": settings.milvus_collection_name,
            "milvus_entities_count": milvus_entities,
            "bm25_indexed_chunks": len(vs._records),
            "embedding_adapter": emb_name,
            "redis_connected": redis_ok,
            "langgraph_checkpointer": _active_checkpointer_name,
        },
    }


@router.get("/overview", response_model=ProjectOverviewResponse)
async def overview() -> ProjectOverviewResponse:
    """返回项目总览信息。"""
    modules = [
        ModuleCard(**get_knowledge_module_snapshot()),
        ModuleCard(**get_payroll_module_snapshot()),
        ModuleCard(**get_personal_module_snapshot()),
        ModuleCard(**get_travel_module_snapshot()),
    ]

    return ProjectOverviewResponse(
        project_name="企业智能办公助手",
        architecture="前后端分离、LangGraph 持久状态编排、Milvus 2.6 + Okapi BM25 + Parent-Child 混合检索与 PostgreSQL/Redis 实时协同",
        graph_blueprint=build_graph_blueprint(),
        modules=modules,
    )
