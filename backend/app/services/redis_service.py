"""Redis 客户端服务。

用于缓存联网搜索结果、会话状态等需要快速读写的数据。
设计目标：
1. 提供统一的 Redis 连接池管理
2. 自动处理连接失败（降级到无缓存模式）
3. 提供简单的 get/set/delete 接口
"""

from __future__ import annotations

import json
import logging
from typing import Any

import redis.asyncio as aioredis

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class RedisService:
    """Redis 客户端服务，提供异步接口。"""

    def __init__(self) -> None:
        """初始化 Redis 客户端。

        如果 Redis 连接失败，不会抛异常，而是标记为不可用状态。
        后续所有操作会走降级逻辑（返回 None / 不写入）。
        """
        self._client: aioredis.Redis | None = None
        self._available = False
        settings = get_settings()

        try:
            # 创建 Redis 连接池
            self._client = aioredis.Redis(
                host=settings.redis_host,
                port=settings.redis_port,
                db=settings.redis_db,
                password=settings.redis_password or None,  # 空字符串转 None
                decode_responses=True,  # 自动把 bytes 转 str
                socket_connect_timeout=2,
                socket_timeout=2,
            )
            self._available = True
            logger.info("Redis 客户端初始化成功（%s:%d）", settings.redis_host, settings.redis_port)
        except Exception as exc:
            logger.warning("Redis 客户端初始化失败，缓存功能降级：%s", exc, exc_info=True)
            self._client = None
            self._available = False

    async def get(self, key: str) -> str | None:
        """从 Redis 读取值。

        Args:
            key: 缓存键

        Returns:
            缓存值（字符串），未命中或 Redis 不可用时返回 None
        """
        if not self._available or self._client is None:
            return None

        try:
            return await self._client.get(key)
        except Exception as exc:
            logger.warning("Redis GET 失败（key=%s）：%s", key, exc)
            return None

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        """写入 Redis。

        Args:
            key: 缓存键
            value: 缓存值（字符串）
            ex: 过期时间（秒），None 表示永不过期

        Returns:
            是否写入成功
        """
        if not self._available or self._client is None:
            return False

        try:
            await self._client.set(key, value, ex=ex)
            return True
        except Exception as exc:
            logger.warning("Redis SET 失败（key=%s）：%s", key, exc)
            return False

    async def delete(self, key: str) -> bool:
        """删除缓存。

        Args:
            key: 缓存键

        Returns:
            是否删除成功
        """
        if not self._available or self._client is None:
            return False

        try:
            await self._client.delete(key)
            return True
        except Exception as exc:
            logger.warning("Redis DELETE 失败（key=%s）：%s", key, exc)
            return False

    async def get_json(self, key: str) -> dict[str, Any] | list | None:
        """读取 JSON 格式的缓存值。

        Args:
            key: 缓存键

        Returns:
            解析后的 JSON 对象，未命中或解析失败时返回 None
        """
        value = await self.get(key)
        if value is None:
            return None

        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            logger.warning("JSON 解析失败（key=%s）：%s", key, exc)
            return None

    async def set_json(self, key: str, value: dict | list, ex: int | None = None) -> bool:
        """写入 JSON 格式的缓存值。

        Args:
            key: 缓存键
            value: 要缓存的 dict 或 list
            ex: 过期时间（秒）

        Returns:
            是否写入成功
        """
        try:
            serialized = json.dumps(value, ensure_ascii=False)
            return await self.set(key, serialized, ex=ex)
        except (TypeError, ValueError) as exc:
            logger.warning("JSON 序列化失败（key=%s）：%s", key, exc)
            return False

    async def close(self) -> None:
        """关闭 Redis 连接（应用退出时调用）。"""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
            self._available = False


# 全局单例
_redis_service: RedisService | None = None


def get_redis_service() -> RedisService:
    """获取 Redis 服务单例。

    线程不安全，仅在异步上下文中使用。
    """
    global _redis_service
    if _redis_service is None:
        _redis_service = RedisService()
    return _redis_service
