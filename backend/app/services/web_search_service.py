"""Bocha Web Search 服务封装。"""

from __future__ import annotations

import hashlib
import logging
from functools import lru_cache

import httpx

from app.core.config import get_settings
from app.models.domain import WebSearchHit, WebSearchResult
from app.services.redis_service import get_redis_service

logger = logging.getLogger(__name__)


class WebSearchService:
    """联网搜索服务。超时/失败即抛异常，由调用方降级。

    自动启用 Redis 缓存：
    - 天气查询：缓存 1 小时（天气预报更新频率）
    - 新闻查询：缓存 30 分钟（实时性要求）
    - 其他查询：缓存 1 小时（通用场景）
    - Redis 不可用时自动降级到直接调 API
    """

    def _build_cache_key(self, query: str, freshness: str | None, max_results: int) -> str:
        """构造缓存 Key。

        格式：bocha:{query_hash}:{freshness}:{max_results}
        用 hash 是因为 query 可能很长，Redis key 有长度限制。
        """
        query_hash = hashlib.md5(query.encode("utf-8")).hexdigest()[:12]
        freshness_part = freshness or "default"
        return f"bocha:{query_hash}:{freshness_part}:{max_results}"

    def _get_cache_ttl(self, query: str) -> int:
        """根据查询类型决定缓存时长（秒）。

        天气查询：1 小时（3600秒）
        包含"新闻""最新"等实时关键词：30 分钟（1800秒）
        其他：1 小时（3600秒）
        """
        query_lower = query.lower()
        if "天气" in query_lower or "weather" in query_lower:
            return 3600  # 1 小时
        if any(kw in query_lower for kw in ("新闻", "最新", "今天", "昨天", "news", "latest")):
            return 1800  # 30 分钟
        return 3600  # 默认 1 小时

    async def search(
        self,
        query: str,
        *,
        max_results: int | None = None,
        freshness: str | None = None,
    ) -> WebSearchResult:
        settings = get_settings()
        limit = max_results if max_results is not None else settings.bocha_max_results

        # 1. 先查 Redis 缓存
        cache_key = self._build_cache_key(query, freshness, limit)
        redis = get_redis_service()
        cached_data = await redis.get_json(cache_key)
        if cached_data is not None:
            logger.info("联网搜索缓存命中（query=%s）", query)
            # 从缓存恢复 WebSearchResult 对象
            return WebSearchResult(
                query=cached_data.get("query", query),
                results=[WebSearchHit(**hit) for hit in cached_data.get("results", [])],
                elapsed_ms=cached_data.get("elapsed_ms", 0),
            )

        # 2. 缓存未命中，调用 Bocha API
        logger.info("联网搜索缓存未命中，调用 API（query=%s）", query)
        url = f"{settings.bocha_base_url.rstrip('/')}/web-search"

        payload = {
            "query": query,
            "count": limit,
            "freshness": freshness or settings.bocha_freshness,
            "summary": True,
        }

        async with httpx.AsyncClient() as client:
            response = await client.post(
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {settings.bocha_api_key}",
                    "Content-Type": "application/json",
                },
                timeout=settings.bocha_timeout_seconds,
            )
            response.raise_for_status()
            data = response.json().get("data", {})

        result = self._parse_response(data, query)

        # 3. 写入缓存
        ttl = self._get_cache_ttl(query)
        cache_data = {
            "query": result.query,
            "results": [hit.model_dump() for hit in result.results],
            "elapsed_ms": result.elapsed_ms,
        }
        await redis.set_json(cache_key, cache_data, ex=ttl)
        logger.info("联网搜索结果已缓存（query=%s, ttl=%ds）", query, ttl)

        return result

    def _parse_response(self, data: dict, query: str) -> WebSearchResult:
        """把 Bocha 返回解析为统一结构。schema 变化时只改这里。"""
        hits: list[WebSearchHit] = []
        raw_results = data.get("webPages", {}).get("value", [])
        for item in raw_results:
            hits.append(
                WebSearchHit(
                    title=str(item.get("name") or ""),
                    url=str(item.get("url") or ""),
                    snippet=str(item.get("summary") or item.get("snippet") or ""),
                    site_name=str(item.get("siteName") or ""),
                    published_at=str(item.get("datePublished") or ""),
                )
            )

        return WebSearchResult(
            query=query,
            results=hits,
            elapsed_ms=data.get("elapsed_ms", 0),
        )


@lru_cache
def get_web_search_service() -> WebSearchService:
    return WebSearchService()


def get_web_search_module_snapshot() -> dict[str, str]:
    return {
        "name": "Bocha 联网搜索",
        "status": "已启用" if get_settings().bocha_enabled else "未配置",
        "highlight": "国内直连，超时自动降级",
        "capability": "支持时效过滤、摘要提取、来源溯源",
    }
