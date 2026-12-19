"""商旅代办节点。

完整工程闭环：
1. 结构化行程抽取（`extract_travel_info`）；
2. 确定性差标硬校验（`evaluate_travel_policy_compliance`）：结合上游 RAG 检索到的制度片段与用户职级角色，
   在后端代码层拦截超标舱位/超预算请求，绝不依赖 Prompt 软约束；
3. 高危写操作人工确认（LangGraph `interrupt()` HITL）：生产环境或开启 `travel_require_approval` 时，
   在真正调用下单接口前强制挂起图状态并推送待确认摘要，用户拒绝则安全取消；
4. 异步非阻塞 + 幂等下单（`create_order_async(..., idempotency_key=...)`）：防止重试或重复恢复产生重复扣款订单。
"""

from __future__ import annotations

import hashlib
from uuid import uuid4

from langgraph.types import interrupt

from app.chains.extraction_chain import extract_travel_info
from app.core.config import get_settings
from app.services.travel_service import evaluate_travel_policy_compliance, get_travel_service


async def travel_booking_node(state: dict) -> dict:
    """抽取商旅信息、执行差标硬校验、按配置触发人工确认并幂等创建订单。"""
    query = str(state["query"])
    current_user = state.get("current_user")
    user_id = getattr(current_user, "user_id", "anonymous")
    user_role = getattr(current_user, "role", "employee")
    session_id = str(state.get("session_id") or "default-session")

    travel_info = await extract_travel_info(query)

    # 1. 确定性差标硬校验（串联上游 knowledge_rag_node 产出的 sources 或通用职级红线）
    allowed, reject_reason = evaluate_travel_policy_compliance(
        query=query,
        travel_info=travel_info,
        user_role=user_role,
        policy_sources=state.get("sources"),
    )
    if not allowed:
        return {
            "travel_info": travel_info.model_dump(),
            "structured_data": {
                "message": reject_reason,
                "policy_rejected": True,
            },
        }

    # 2. 高危写操作人工确认挂起（生产环境、开启 travel_require_approval 或用户在指令中显式要求“先确认/审批确认”时触发）
    settings = get_settings()
    explicit_confirm_requested = any(
        kw in query for kw in ("先让我确认", "人工确认", "审批确认", "确认后再下单", "待我确认")
    )
    approval_id = ""
    if settings.travel_require_approval or settings.app_env == "production" or explicit_confirm_requested:
        default_approval_id = f"apr-{uuid4().hex[:10]}"
        decision = interrupt(
            {
                "approval_id": default_approval_id,
                "action_type": "travel_booking",
                "summary": travel_info.model_dump(),
                "message": (
                    f"请确认差旅行程：{travel_info.date} {travel_info.from_city} → {travel_info.to_city} "
                    f"（{travel_info.passengers} 人，{travel_info.cabin_class}）。确认后将正式提交订单。"
                ),
            }
        )
        approved = bool(isinstance(decision, dict) and decision.get("approved"))
        approval_id = str(decision.get("approval_id") or default_approval_id) if isinstance(decision, dict) else default_approval_id
        if not approved:
            reason = str(decision.get("reason") or "用户取消了商旅下单") if isinstance(decision, dict) else "用户取消了商旅下单"
            return {
                "travel_info": travel_info.model_dump(),
                "structured_data": {
                    "message": f"已取消本次商旅预订：{reason}。",
                    "cancelled": True,
                },
            }

    # 3. 生成确定性幂等键：绑定用户 + 会话 + 行程指纹（或审批单号），防止重试重复下单
    fingerprint = hashlib.sha256(
        f"{user_id}:{session_id}:{approval_id}:{travel_info.model_dump_json()}".encode("utf-8")
    ).hexdigest()[:20]
    idempotency_key = f"trv-{fingerprint}"

    order = await get_travel_service().create_order_async(
        travel_info,
        user_id=user_id,
        idempotency_key=idempotency_key,
    )
    return {
        "travel_info": travel_info.model_dump(),
        "structured_data": {"travel_order": order.model_dump()},
    }
