"""中间件与异常处理。

包含：
1. RequestLoggingMiddleware：脱敏请求耗时日志；
2. SlidingWindowRateLimitMiddleware：按客户端标识（Bearer Token 指纹或客户端 IP）执行每分钟请求数（RPM）限流，
   防止异常脚本或死循环刷爆大模型配额。
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.config import get_settings
from app.core.logging import redact_sensitive_text

logger = logging.getLogger(__name__)


class SlidingWindowRateLimitMiddleware(BaseHTTPMiddleware):
    """轻量滑动窗口 RPM 限流中间件（基于用户令牌指纹或客户端 IP）。"""

    def __init__(self, app) -> None:
        super().__init__(app)
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def _client_key(self, request: Request) -> str:
        auth = request.headers.get("authorization", "")
        if auth.startswith("Bearer ") and len(auth) > 16:
            digest = hashlib.sha256(auth.encode("utf-8")).hexdigest()[:16]
            return f"tok:{digest}"
        host = request.client.host if request.client and request.client.host else "local"
        return f"ip:{host}"

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[JSONResponse]],
    ) -> JSONResponse:
        rpm_limit = get_settings().rate_limit_rpm
        if rpm_limit <= 0 or request.url.path.endswith("/health"):
            return await call_next(request)

        now = time.monotonic()
        window_start = now - 60.0
        bucket = self._buckets[self._client_key(request)]
        while bucket and bucket[0] < window_start:
            bucket.popleft()

        if len(bucket) >= rpm_limit:
            return JSONResponse(
                status_code=429,
                content={"detail": f"请求过于频繁（上限 {rpm_limit} 次/分钟），请稍后重试。"},
            )

        bucket.append(now)
        return await call_next(request)


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """记录请求日志（自动脱敏路径与敏感参数）。"""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[JSONResponse]],
    ) -> JSONResponse:
        started_at = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started_at) * 1000
        logger.info(
            "%s %s -> %s (%.2fms)",
            request.method,
            redact_sensitive_text(str(request.url.path)),
            response.status_code,
            elapsed_ms,
        )
        return response


async def global_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    """统一异常响应。"""
    logger.exception("未处理异常：%s", redact_sensitive_text(str(exc)))
    return JSONResponse(
        status_code=500,
        content={"message": "服务暂时不可用，请稍后重试。"},
    )
