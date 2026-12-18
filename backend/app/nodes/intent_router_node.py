"""一、意图路由节点（含多轮对话指代消解与复合任务路由）。"""

from __future__ import annotations

from app.chains.intent_chain import classify_intent
from app.services.query_rewrite_service import resolve_conversational_query


async def intent_router_node(state: dict) -> dict:
    """1. 先结合最近对话历史做省略指代补全，再识别用户意图（支持单意图与 travel_with_policy 复合意图）。"""
    raw_query = state["query"]
    resolved_query = resolve_conversational_query(raw_query, state.get("chat_history"))
    result = await classify_intent(resolved_query)
    updates: dict[str, object] = {
        "intent": result.intent,
        "confidence": result.confidence,
        "candidate_intents": result.candidate_intents,
        "routing_reason": result.reason,
    }
    # 若多轮追问消解出了完整独立查询，同步更新 query 供下游检索/商旅/天气节点直接使用
    if resolved_query != raw_query:
        updates["query"] = resolved_query
    return updates


def route_by_intent(state: dict) -> str:
    """2. 根据意图决定下一节点。"""
    mapping = {
        "knowledge": "knowledge_rag_node",           # 知识库问答
        "travel_with_policy": "knowledge_rag_node",  # 复合任务：先检索差旅标准，再接力进入 travel_booking_node
        "salary": "auth_check_node",                 # 薪酬查询（前置权限核验）
        "personal": "auth_check_node",               # 个人信息（前置权限核验）
        "travel": "travel_booking_node",             # 纯商旅预订
        "web_research_write": "web_search_node",     # 联网搜索 + 写作
        "direct_write": "planner_node",              # 直接写作（按大纲分段生成）
        "chitchat": "planner_node",                  # 闲聊快速通道
        "clarify": "planner_node",                   # 低置信度反问澄清
    }
    return mapping.get(state.get("intent", "clarify"), "planner_node")
