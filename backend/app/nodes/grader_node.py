"""检索评估节点与企业内外部知识边界路由守卫。

核心职责与修复说明：
1. 完整父块上下文与真实精排分对齐：
   原版在 `citations` 存在时仅将 180 字截断 `snippet` 和硬编码 `score=0.0`、`page_num=1` 送入评估器，
   导致答案位于长条款/表格中后段时被误判为不相关，且离线评估恒得 0 分。
   现将 `citations` 与 `sources` 按 `chunk_id` / `doc_id` / 位置对齐，把回填后的完整父块 `content`、
   真实页码与真实精排分完整传入 `grade_retrieval`。
2. 企业内部问题公网隔离（Data Leakage & Fabrication Guard）：
   当内部制度查询（含“公司/我司/研发部/员工手册/年终奖/审批流/董事会”等企业私有语境标识）
   在当前用户 ACL 可见知识库中未命中或相关性不足时，**严禁**跳转到公网 `web_search_node` 外发内部问题或拿公网文章拼凑公司制度，
   而是直接路由回 `generate_node` 输出诚实、有边界的拒答提示；仅非企业私有的公开知识查询允许走 CRAG 公网补充检索。
"""

from __future__ import annotations

from typing import Any

from app.chains.grading_chain import grade_retrieval
from app.models.knowledge_retrieval import CitationItem

# 企业内部专属语境词：命中且 intent=="knowledge" 时，知识库未命中严禁外发公网搜索引擎
INTERNAL_ENTERPRISE_MARKERS: tuple[str, ...] = (
    "公司",
    "我司",
    "本司",
    "咱们公司",
    "我们部门",
    "本部门",
    "内部",
    "员工手册",
    "研发部",
    "财务部",
    "人事部",
    "行政部",
    "法务部",
    "董事会",
    "高管",
    "工号",
    "职级",
    "年终奖",
    "绩效系数",
    "审批流",
    "OA",
    "差标",
    "差旅标准",
    "报销制度",
    "考勤制度",
    "保密制度",
)


def is_internal_enterprise_query(state: dict[str, Any]) -> bool:
    """判定当前未命中的知识查询是否属于企业内部私有制度问题（禁止回退公网搜索）。"""
    if state.get("forbid_web_fallback"):
        return True
    if state.get("intent") != "knowledge":
        return False
    query = str(state.get("query", "") or "").strip()
    if not query:
        return False
    return any(marker.lower() in query.lower() for marker in INTERNAL_ENTERPRISE_MARKERS)


def _match_source_for_citation(
    citation: CitationItem,
    idx: int,
    sources: list[dict[str, Any]],
    by_chunk_id: dict[str, dict[str, Any]],
    by_doc_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """为单条 CitationItem 查找对应的完整 source 字典，补齐全文 content、真实页码与精排得分。"""
    if citation.chunk_id and citation.chunk_id in by_chunk_id:
        return by_chunk_id[citation.chunk_id]
    if idx < len(sources):
        candidate = sources[idx]
        if not citation.doc_id or str(candidate.get("doc_id", "")) in {"", citation.doc_id}:
            return candidate
    if citation.doc_id and citation.doc_id in by_doc_id:
        return by_doc_id[citation.doc_id]
    return {}


async def grader_node(state: dict) -> dict:
    """评估检索候选（完整父块正文 + 真实精排分）是否足以回答用户查询。"""
    citations: list[CitationItem] = state.get("citations", [])
    sources: list[dict[str, Any]] = state.get("sources", [])

    by_chunk_id = {
        str(item.get("chunk_id")): item
        for item in sources
        if isinstance(item, dict) and item.get("chunk_id")
    }
    by_doc_id: dict[str, dict[str, Any]] = {}
    for item in sources:
        if isinstance(item, dict) and item.get("doc_id") and str(item["doc_id"]) not in by_doc_id:
            by_doc_id[str(item["doc_id"])] = item

    if citations:
        documents = []
        for idx, c in enumerate(citations):
            matched_src = _match_source_for_citation(c, idx, sources, by_chunk_id, by_doc_id)
            full_content = str(matched_src.get("content") or c.snippet or matched_src.get("snippet", ""))
            documents.append(
                {
                    "source_file": c.source_file or str(matched_src.get("source_file", "")),
                    "page_num": int(matched_src.get("page_num", 1) or 1),
                    "content": full_content,
                    "score": float(matched_src.get("score", 0.0) or 0.0),
                }
            )
    else:
        documents = [
            {
                "source_file": item.get("source_file", ""),
                "page_num": item.get("page_num", 1),
                "content": item.get("content") or item.get("snippet", ""),
                "score": item.get("score", 0.0),
            }
            for item in sources
        ]

    result = await grade_retrieval(state["query"], documents)
    return {
        "relevant": result.relevant,
        "retrieval_score": result.score,
        "retrieval_reason": result.reason,
    }


def route_after_grade(state: dict) -> str:
    """根据评估结果、意图类型与企业安全边界决定下一节点。

    路由策略：
    1. 跨节点复合任务 `travel_with_policy`：携带检索到的差旅制度进入 `travel_booking_node`；
    2. 检索结果相关（`relevant=True`）：进入 `generate_node` 基于依据生成回答；
    3. 检索结果不相关或无权限未命中（`relevant=False`）：
       - 若判定为**企业内部制度/部门私有问题**（`is_internal_enterprise_query`），直接进入 `generate_node`
         做受控拒答，绝不把内部问题泄漏至外部公网搜索引擎；
       - 若为通用公开知识查询，则进入 `web_search_node` 执行 CRAG 联网补充检索。
    """
    if state.get("intent") == "travel_with_policy":
        return "travel_booking_node"
    if state.get("relevant"):
        return "generate_node"
    if is_internal_enterprise_query(state):
        return "generate_node"
    return "web_search_node"
