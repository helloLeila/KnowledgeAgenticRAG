"""一 、意图路由节点。"""

from __future__ import annotations

from app.chains.intent_chain import classify_intent


async def intent_router_node(state: dict) -> dict:
    """1. 识别用户意图（intent）。"""
    result = await classify_intent(state["query"])
    return {
        "intent": result.intent,
        "confidence": result.confidence,  #意图识别的信心分数 在app/core/config默认配置0.7，低于0.7就clarify反问用户
        "candidate_intents": result.candidate_intents, # 候选意图列表，clarify的时候反问用户
        "routing_reason": result.reason, # 路由决策原因（可选，供调试使用）
    }


def route_by_intent(state: dict) -> str:
    """2. 根据意图决定下一节点。"""
    mapping = {
        "knowledge": "knowledge_rag_node",#知识库
        "salary": "auth_check_node", # 薪酬（需要权限检查）
        "personal": "auth_check_node",#个人信息（需要权限检查）
        "travel": "travel_booking_node",#商旅
        "web_research_write": "web_search_node", #联网搜索+写作
        "direct_write": "planner_node", #直接写作，按照大纲分段生成
        "chitchat": "planner_node",# 闲聊 走固定回答
        "clarify": "planner_node",#意图不清 反向问用户
    }
    return mapping.get(state.get("intent", "clarify"), "planner_node")
