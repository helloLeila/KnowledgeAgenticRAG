"""回答忠实度与幻觉核验节点（Hallucination & Groundedness Check）。

生产化升级说明：
1. 告别原先只做 `bool(sources)` 的非空判断，升级为针对知识库问答（`knowledge`）的确定性事实与引用核验：
   - **引用越界核验**：检查回答中标注的 `[C1]..[CN]` 是否超出实际检索到的 `sources` 长度；
   - **关键数字/比例溯源核验**：提取回答中出现的金额、天数、百分比、年份等数值断言，核验其是否在检索原文 `sources`
     （或用户原问题）中有据可查，精准拦截大模型“张冠李戴、私自编造报销限额/天数”的高危幻觉；
2. 解决「边流式吐字」与「后置校验打回重写」的协议冲突：
   - 当核验未通过且尚未达到最大重试上限时，先通过 `runtime.context.streamer.push_reset(...)` 向前端推送 `reset` 事件
     清空上一版未通过校验的草稿气泡，并把 `grounding_feedback` 写回 `GraphState` 指导 `generate_node` 严格重写；
   - 达到重试上限仍无法对齐原文依据时，同样发送 `reset` 并输出安全保守拒答。
"""

from __future__ import annotations

import re
from typing import Any

from app.core.config import get_settings

_CITATION_TAG_RE = re.compile(r"\[C(\d+)\]")
# 匹配具有业务实质含义的数字断言（带单位或 2 位以上数值，忽略 1./2. 序号列表）
_NUMERIC_CLAIM_RE = re.compile(
    r"(?<!\[C)(\d+(?:\.\d+)?)\s*(?:元|万元|天|日|个月|月|年|周岁|小时|%|％|折|倍)"
)
_REFUSAL_MARKERS = ("未查到", "暂无相关", "不足以", "无法确认", "未找到足够", "无法在现有上下文")


def verify_answer_groundedness(
    *,
    query: str,
    final_answer: str,
    sources: list[dict[str, Any]],
) -> tuple[bool, str]:
    """核验回答中的引用编号与数值断言是否完全受检索证据支持。

    返回 `(is_grounded, feedback_reason)`。
    """
    text = (final_answer or "").strip()
    if not text:
        return False, "生成回答为空"

    # 若回答本身已是合规拒答表述，直接放行
    if any(marker in text for marker in _REFUSAL_MARKERS):
        return True, ""

    if not sources:
        return False, "缺少任何可用知识库来源支撑该结论，必须明确拒答而不能凭空回答"

    # 1. 引用编号合法性检查
    cited_indices = [int(m) for m in _CITATION_TAG_RE.findall(text)]
    invalid_citations = [idx for idx in cited_indices if idx < 1 or idx > len(sources)]
    if invalid_citations:
        return False, f"引用了不存在的来源编号 {invalid_citations}（当前仅有 C1..C{len(sources)}）"

    if not get_settings().enable_grounding_check:
        return True, ""

    # 2. 数值与单位断言溯源检查（同时支持阿拉伯数字与常见中文数字映射）
    evidence_corpus = query + "\n" + "\n".join(
        str(item.get("content") or item.get("snippet") or "") for item in sources
    )
    cn_num_map = {
        "1": "一", "2": "二", "3": "三", "4": "四", "5": "五",
        "6": "六", "7": "七", "8": "八", "9": "九", "10": "十",
        "12": "十二", "15": "十五", "16": "十六", "20": "二十", "30": "三十",
        "50": "五十", "60": "六十", "100": "一百", "150": "一百五十",
        "200": "二百", "300": "三百",
    }

    unsupported_numbers: list[str] = []
    for num_str in _NUMERIC_CLAIM_RE.findall(text):
        if num_str in evidence_corpus:
            continue
        cn_equiv = cn_num_map.get(num_str)
        if cn_equiv and cn_equiv in evidence_corpus:
            continue
        unsupported_numbers.append(num_str)

    if unsupported_numbers:
        uniq = sorted(set(unsupported_numbers))
        return (
            False,
            f"回答中出现了检索证据未提及的数值 {uniq}，重写时必须严格只使用原文中真实存在的数字或明确说明未规定",
        )

    return True, ""


async def hallucination_check_node(state: dict, runtime: Any = None) -> dict:
    """检查回答是否有充分依据；打回重写或降级拒答前向前端发送流式 reset 事件消除拼接冲突。"""
    intent = state.get("intent")
    final_answer = str(state.get("final_answer", ""))
    sources = list(state.get("sources") or [])
    retry_count = int(state.get("retry_count", 0))
    streamer = getattr(getattr(runtime, "context", None), "streamer", None) if runtime is not None else None

    grounded = True
    feedback = ""

    if intent == "knowledge":
        grounded, feedback = verify_answer_groundedness(
            query=str(state.get("query", "")),
            final_answer=final_answer,
            sources=sources,
        )
    elif intent in {"salary", "personal", "travel", "travel_with_policy"}:
        grounded = bool(state.get("structured_data"))
        if not grounded:
            feedback = "缺少结构化业务执行结果"

    updates: dict[str, Any] = {"grounded": grounded, "grounding_feedback": feedback}
    if not grounded:
        updates["retry_count"] = retry_count + 1
        max_retries = get_settings().max_retry_count
        if updates["retry_count"] >= max_retries:
            safe_fallback = "我暂时无法在当前授权的知识库上下文中核实该答案的关键依据，建议查阅原始制度或联系相关部门确认。"
            if streamer is not None:
                await streamer.push_reset(reason=feedback or "已达忠实度重试上限，切换安全保守回答")
                for ch in safe_fallback:
                    await streamer.push_token(ch)
            updates["final_answer"] = safe_fallback
            updates["grounded"] = True
        else:
            # 即将路由回 generate_node 重写：先通知前端清空刚才流式吐出的未过审草稿！
            if streamer is not None:
                await streamer.push_reset(reason=feedback or "检测到未受原文支持的表述，正在基于证据重新生成")
    return updates


def route_after_hallucination_check(state: dict) -> str:
    """根据忠实度核验结果决定结束或回退重写。"""
    if state.get("grounded"):
        return "__end__"
    return "generate_node"
