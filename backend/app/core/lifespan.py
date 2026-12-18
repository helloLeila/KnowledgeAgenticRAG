"""应用生命周期钩子。"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from app.agents.office_assistant_graph import close_checkpointer, init_checkpointer
from app.core.config import get_settings
from app.services.business_db_service import get_business_database_service
from app.services.knowledge_service import get_knowledge_service

logger = logging.getLogger(__name__)


@asynccontextmanager
async def app_lifespan(_: FastAPI) -> AsyncIterator[None]:
    """在启动和关闭时管理数据库连接、持久化 Checkpointer 与轻量索引就绪检查。

    优化说明：
    - 移除原先每次启动都同步全量执行的 `rebuild_index()`，改为 `ensure_index_ready()`
      优先从持久化索引毫秒级加载，彻底消除大规模文档下滚动发布卡死的问题；
    - 启动期自动探测并挂载 PostgreSQL Checkpointer（不可达时在开发/测试环境平滑回退内存 Saver）。
    """
    settings = get_settings()
    get_business_database_service()
    get_knowledge_service().ensure_index_ready()
    await init_checkpointer()
    logger.info("应用启动：%s，环境=%s", settings.app_name, settings.app_env)
    try:
        yield
    finally:
        await close_checkpointer()
        logger.info("应用关闭：%s", settings.app_name)
