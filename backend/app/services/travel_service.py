"""商旅服务。

生产化升级说明：
1. 新增 `create_order_async` 基于 `httpx.AsyncClient` 非阻塞调用外部商旅网关，解决原同步 `httpx.post` 阻塞 FastAPI 事件循环的问题；
2. 生产环境硬护栏：`app_env == "production"` 时严禁在第三方接口故障时静默回退生成 `provider="local"` 假确认订单；
3. 写操作幂等保障：基于关系库 `travel_orders` 表按 `idempotency_key` 去重，确保超时重试或用户重复点击确认绝不重复下单；
4. 差标确定性硬校验（`evaluate_travel_policy_compliance`）：将检索到的制度约束下沉到后端代码层校验舱位与预算，不依赖 Prompt 软约束。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from sqlalchemy import text

from app.core.config import get_settings
from app.models.domain import TravelInfo, TravelOrder

logger = logging.getLogger(__name__)

EXACT_DATE_PATTERN = re.compile(r"(\d{4}-\d{2}-\d{2})")
WEEKDAY_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
BUDGET_MENTION_RE = re.compile(r"(?:预算|酒店|住宿|房价|标准|单价)[^\d]{0,6}(\d{3,5})\s*元?")
POLICY_CAP_RE = re.compile(r"(?:上限|不超过|标准为|限额|最高)[^\d]{0,6}(\d{3,4})\s*元")


def evaluate_travel_policy_compliance(
    *,
    query: str,
    travel_info: TravelInfo,
    user_role: str,
    policy_sources: list[dict[str, Any]] | None = None,
) -> tuple[bool, str]:
    """基于检索到的企业差旅制度与用户角色执行确定性差标硬校验。

    返回 `(allowed, reject_reason)`：
    - `allowed=True`：符合差标，允许进入审批挂起或下单；
    - `allowed=False`：违反差标硬红线，直接拦截并返回带制度引用依据的拒绝说明。
    """
    sources = list(policy_sources or [])
    policy_text = "\n".join(str(s.get("content") or s.get("snippet") or "") for s in sources)
    citation_ref = f"（依据：{sources[0].get('source_file', '企业差旅制度')} [C1]）" if sources else "（依据：企业差旅管理规定）"

    # 规则 1：舱位硬校验——普通员工禁止预订公务舱/头等舱
    restricted_cabins = ("头等舱", "公务舱", "商务舱")
    requested_cabin = travel_info.cabin_class or ""
    if user_role == "employee" and (
        any(c in requested_cabin for c in restricted_cabins)
        or any(c in query for c in restricted_cabins)
    ):
        return (
            False,
            f"差标校验未通过：当前角色（普通员工）仅允许预订经济舱，不支持预订「{requested_cabin or '公务舱/头等舱'}」{citation_ref}。如需升级请走线下特批流程。",
        )

    # 规则 2：预算限额硬校验——从检索到的制度正文中提取住宿/单日上限并与用户声明预算比对
    budget_match = BUDGET_MENTION_RE.search(query)
    if budget_match:
        requested_budget = int(budget_match.group(1))
        caps = [int(m) for m in POLICY_CAP_RE.findall(policy_text) if 200 <= int(m) <= 3000]
        # 若知识库命中了具体限额取匹配上限，未命中具体数字时普通员工默认一线城市上限 800 元
        effective_cap = max(caps) if caps else (800 if user_role == "employee" else 1500)
        if requested_budget > effective_cap:
            return (
                False,
                f"差标校验未通过：申请预算 {requested_budget} 元超出当前职级差旅标准上限 {effective_cap} 元{citation_ref}，已拦截自动下单。",
            )

    return True, ""


class TravelService:
    """处理商旅日期归一化、幂等防重与外部网关异步下单。"""

    def normalize_date_text(self, text_input: str) -> str:
        """把相对日期转换成 YYYY-MM-DD 日期文本。"""
        exact_date_match = EXACT_DATE_PATTERN.search(text_input)
        if exact_date_match:
            return exact_date_match.group(1)

        next_week_match = re.search(r"下周([一二三四五六日天])", text_input)
        if next_week_match:
            return self._resolve_weekday_date(WEEKDAY_MAP[next_week_match.group(1)], include_next_week=True)

        current_week_match = re.search(r"周([一二三四五六日天])", text_input)
        if current_week_match:
            return self._resolve_weekday_date(WEEKDAY_MAP[current_week_match.group(1)], include_next_week=False)

        if "明天" in text_input:
            return (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
        if "后天" in text_input:
            return (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d")
        return text_input

    async def create_order_async(
        self,
        travel_info: TravelInfo,
        *,
        user_id: str = "anonymous",
        idempotency_key: str = "",
    ) -> TravelOrder:
        """异步创建商旅订单（支持幂等去重 + 生产环境禁止静默假单回退）。"""
        if idempotency_key:
            cached = self._lookup_idempotent_order(idempotency_key)
            if cached is not None:
                return cached

        settings = get_settings()
        allow_fallback = settings.travel_api_fallback_enabled and settings.app_env != "production"

        order: TravelOrder | None = None
        if settings.travel_api_base_url:
            try:
                order = await self._forward_order_async(travel_info, idempotency_key=idempotency_key)
            except Exception:
                if not allow_fallback:
                    raise
        elif settings.app_env == "production":
            raise RuntimeError("生产环境未配置 TRAVEL_API_BASE_URL，拒绝生成本地模拟订单")

        if order is None:
            order = self._create_local_order(travel_info)

        if idempotency_key:
            self._save_idempotent_order(idempotency_key, user_id=user_id, order=order)
        return order

    def create_order(self, travel_info: TravelInfo) -> TravelOrder:
        """同步创建接口（保留给旧同步 Tool / 单测兼容调用；生产环境同样禁止静默回退假单）。"""
        settings = get_settings()
        allow_fallback = settings.travel_api_fallback_enabled and settings.app_env != "production"

        if settings.travel_api_base_url:
            try:
                return self._forward_order(travel_info)
            except Exception:
                if not allow_fallback:
                    raise
        elif settings.app_env == "production":
            raise RuntimeError("生产环境未配置 TRAVEL_API_BASE_URL，拒绝生成本地模拟订单")

        return self._create_local_order(travel_info)

    def _lookup_idempotent_order(self, idempotency_key: str) -> TravelOrder | None:
        """按幂等键查询已落库订单，防止重复提交。"""
        try:
            from app.services.business_db_service import get_business_database_service

            engine = get_business_database_service()._engine
            with engine.begin() as conn:
                row = conn.execute(
                    text("SELECT payload_json FROM travel_orders WHERE idempotency_key = :k"),
                    {"k": idempotency_key},
                ).mappings().first()
            if row and row["payload_json"]:
                return TravelOrder.model_validate_json(str(row["payload_json"]))
        except Exception as exc:
            logger.debug("幂等订单查询跳过：%s", exc)
        return None

    def _save_idempotent_order(self, idempotency_key: str, *, user_id: str, order: TravelOrder) -> None:
        """持久化幂等订单记录（主键冲突时自动忽略）。"""
        try:
            from app.services.business_db_service import get_business_database_service

            db_svc = get_business_database_service()
            payload_json = order.model_dump_json()
            created_at = datetime.now(UTC).isoformat()
            if db_svc.backend_name == "postgres":
                sql = """
                INSERT INTO travel_orders (idempotency_key, order_id, user_id, status, provider, payload_json)
                VALUES (:k, :oid, :uid, :st, :prov, :payload)
                ON CONFLICT (idempotency_key) DO NOTHING
                """
                params = {
                    "k": idempotency_key,
                    "oid": order.order_id,
                    "uid": user_id,
                    "st": order.status,
                    "prov": order.provider,
                    "payload": payload_json,
                }
            else:
                sql = """
                INSERT OR IGNORE INTO travel_orders
                (idempotency_key, order_id, user_id, status, provider, payload_json, created_at)
                VALUES (:k, :oid, :uid, :st, :prov, :payload, :ca)
                """
                params = {
                    "k": idempotency_key,
                    "oid": order.order_id,
                    "uid": user_id,
                    "st": order.status,
                    "prov": order.provider,
                    "payload": payload_json,
                    "ca": created_at,
                }
            with db_svc._engine.begin() as conn:
                conn.execute(text(sql), params)
        except Exception as exc:
            logger.warning("保存商旅幂等记录失败（key=%s）：%s", idempotency_key, exc)

    def _create_local_order(self, travel_info: TravelInfo) -> TravelOrder:
        """返回本地模拟订单结果（仅非生产环境允许）。"""
        order_id = f"TRV-{uuid4().hex[:8].upper()}"
        return TravelOrder(
            order_id=order_id,
            status="confirmed",
            itinerary_summary=self._build_summary(travel_info),
            provider="local",
        )

    async def _forward_order_async(self, travel_info: TravelInfo, *, idempotency_key: str = "") -> TravelOrder:
        """使用 httpx.AsyncClient 非阻塞转发外部商旅接口，并透传 Idempotency-Key 请求头。"""
        settings = get_settings()
        api_url = f"{settings.travel_api_base_url.rstrip('/')}/{settings.travel_api_path.lstrip('/')}"
        headers = {"Content-Type": "application/json"}
        if settings.travel_api_auth_token:
            headers["Authorization"] = f"Bearer {settings.travel_api_auth_token}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        async with httpx.AsyncClient(timeout=settings.travel_api_timeout_seconds) as client:
            response = await client.post(api_url, json=travel_info.model_dump(), headers=headers)
            response.raise_for_status()
            payload = response.json()

        return self._parse_provider_payload(payload, travel_info, settings.travel_api_base_url)

    def _forward_order(self, travel_info: TravelInfo) -> TravelOrder:
        """同步转发外部商旅接口（保留向后兼容单测 monkeypatch httpx.post）。"""
        settings = get_settings()
        api_url = f"{settings.travel_api_base_url.rstrip('/')}/{settings.travel_api_path.lstrip('/')}"
        headers = {"Content-Type": "application/json"}
        if settings.travel_api_auth_token:
            headers["Authorization"] = f"Bearer {settings.travel_api_auth_token}"

        response = httpx.post(
            api_url,
            json=travel_info.model_dump(),
            headers=headers,
            timeout=settings.travel_api_timeout_seconds,
        )
        response.raise_for_status()
        return self._parse_provider_payload(response.json(), travel_info, settings.travel_api_base_url)

    def _parse_provider_payload(self, payload: dict[str, Any], travel_info: TravelInfo, base_url: str) -> TravelOrder:
        return TravelOrder(
            order_id=str(payload.get("order_id") or payload.get("id") or f"EXT-{uuid4().hex[:8].upper()}"),
            status=str(payload.get("status") or "submitted"),
            itinerary_summary=str(
                payload.get("itinerary_summary") or payload.get("summary") or self._build_summary(travel_info)
            ),
            provider=str(payload.get("provider") or self._extract_provider_name(base_url)),
            booking_reference=self._string_or_none(payload.get("booking_reference") or payload.get("reference")),
        )

    def _build_summary(self, travel_info: TravelInfo) -> str:
        return (
            f"{travel_info.date} {travel_info.from_city} -> {travel_info.to_city}，"
            f"{travel_info.passengers} 人，{travel_info.cabin_class}"
        )

    def _resolve_weekday_date(self, target_weekday: int, *, include_next_week: bool) -> str:
        today = datetime.now()
        days_ahead = target_weekday - today.weekday()
        if include_next_week:
            days_ahead += 7
        elif days_ahead <= 0:
            days_ahead += 7
        return (today + timedelta(days=days_ahead)).strftime("%Y-%m-%d")

    def _extract_provider_name(self, base_url: str) -> str:
        hostname = urlparse(base_url).hostname or "external"
        return hostname.split(".")[0] or "external"

    def _string_or_none(self, value: object) -> str | None:
        if value is None:
            return None
        text_val = str(value).strip()
        return text_val or None


@lru_cache
def get_travel_service() -> TravelService:
    return TravelService()


def get_travel_module_snapshot() -> dict[str, str]:
    return {
        "name": "商旅预订",
        "status": "已启用",
        "highlight": "支持差标硬校验、人工审批挂起（HITL）与幂等异步下单",
        "capability": "自动抽取行程、校验职级差标、确认后提交外部商旅网关",
    }
