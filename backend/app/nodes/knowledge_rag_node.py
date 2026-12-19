"""知识检索节点。

本节点位于 LangGraph 工作流的知识检索环节，对应 RAG 流程中的
"Rewrite → ACL → Hybrid Retrieval → RRF → Rerank → Grounded Answer" 阶段。

上游接收 state["query"] 与可选的 state["user"]，下游把检索结果写入 state，
供 grader_node 评估与 generate_node 生成带引用的回答。

兼容说明：
本节点已接入新的 run_retrieval_pipeline 链路，返回 KnowledgeAnswerPayload 中的
 citations 与 retrieval_debug；同时保留 draft_answer / sources / retrieved_docs
旧格式字段，保证 grader_node 与 generate_node 等下游节点在过渡期间正常工作。
"""

from __future__ import annotations

import inspect

from langchain_core.documents import Document

from app.chains.rag_chain import run_retrieval_pipeline
from app.core.security import CurrentUser


async def knowledge_rag_node(state: dict) -> dict:
    """执行知识库检索（适配新 RAG 链路）。

    本节点调用 run_retrieval_pipeline 执行完整的检索链路，然后把返回的
    KnowledgeAnswerPayload 映射为 LangGraph state 中的多个字段（给后面节点用的材料（答案、参考文档、来源、引用））。 兼容新旧数据格式，为下游节点提供统一的状态数据输出。

    Args:
        state: 工作流状态字典，必须包含 query 与已认证的 current_user
        传入：用户搜索问题 + 登录用户身份权限（部门、角色、查看范围）
    执行：根据用户权限筛掉看不到的文档，再执行整套检索逻辑
    Returns:
        包含检索文档、草稿答案、引用来源、调试信息的状态字典
        即合规可查看的知识库文本片段，依托资料生成的回答内容，回答对应的原文资料出处，检索全流程日志（排查报错使用）
    参数：
    - state: LangGraph 工作流状态字典，必须包含 "query" 和 "current_user" 键。
      current_user 用于 ACL 解析；缺失或类型错误时拒绝检索。
    
    """

    # 1. 提取查询语句与当前用户（用于ACL权限过滤）
    query = state["query"]
    user = state.get("current_user")

    # 未认证身份不能降级为开放检索策略。
    if not isinstance(user, CurrentUser):
        raise PermissionError("知识检索需要有效的登录用户身份")
    # 3. 执行标准RAG检索流水线（在图编排内跳过阻塞式草稿生成，交由下游 generate_node 单次流式生成）
    pipeline_params = inspect.signature(run_retrieval_pipeline).parameters
    if "generate_answer" in pipeline_params:
        payload = await run_retrieval_pipeline(query, user=user, generate_answer=False)
    else:
        payload = await run_retrieval_pipeline(query, user=user)

    # 建立 chunk_id / doc_id -> 完整候选映射，保留完整 content、真实 page_num、section_path 与 score，
    # 避免被 180 字 snippet 截断。
    raw_candidates = (
        payload.retrieval_debug.reranked_top
        if payload.retrieval_debug and payload.retrieval_debug.reranked_top
        else []
    )
    candidate_by_chunk: dict[str, dict] = {}
    candidate_by_doc: dict[str, dict] = {}
    for item in raw_candidates:
        if isinstance(item, dict):
            cid = str(item.get("chunk_id", ""))
            did = str(item.get("doc_id", ""))
            if cid and cid not in candidate_by_chunk:
                candidate_by_chunk[cid] = item
            if did and did not in candidate_by_doc:
                candidate_by_doc[did] = item

    # 4. 构造来源列表（保留完整 content + 真实页码 + 章节路径 + 分数，同时兼容旧 snippet 字段）
    sources = []
    retrieved_docs = []
    for c in payload.citations:
        matched = candidate_by_chunk.get(c.chunk_id) or candidate_by_doc.get(c.doc_id) or {}
        full_content = str(matched.get("content") or c.snippet)
        page_num = int(matched.get("page_num", 1) or 1)
        department = str(matched.get("department", ""))
        doc_type = str(matched.get("doc_type", ""))
        score = float(matched.get("score", 0.0) or 0.0)
        section_path = c.section_path or str(matched.get("section_path", ""))

        sources.append(
            {
                "doc_id": c.doc_id,
                "chunk_id": c.chunk_id,
                "parent_id": str(matched.get("parent_id", "")),
                "version": c.version or str(matched.get("version", "")),
                "source_file": c.source_file,
                "section_path": section_path,
                "page_num": page_num,
                "department": department,
                "score": score,
                "rrf_score": float(matched.get("rrf_score", 0.0) or 0.0),
                "rerank_score": float(matched.get("rerank_score", score) or score),
                "rerank_provider": str(matched.get("rerank_provider", "")),
                "snippet": c.snippet,
                "content": full_content,
            }
        )
        retrieved_docs.append(
            Document(
                page_content=full_content,
                metadata={
                    "doc_id": c.doc_id,
                    "chunk_id": c.chunk_id,
                    "source_file": c.source_file,
                    "section_path": section_path,
                    "page_num": page_num,
                    "department": department,
                    "doc_type": doc_type,
                    "score": score,
                },
            )
        )
   # 6. 输出状态：给后面节点用的材料（答案、参考文档、来源、引用），新老格式并存，保证系统平滑兼容与升级
    """返回值：
    包含以下键的字典：
    - draft_answer: 检索生成的回答文本（旧格式，供 generate_node 使用）；
    - sources: 旧格式来源列表（供 grader_node 与 generate_node 兼容使用）；
    - retrieved_docs: Document 列表（旧格式，供 generate_node 兼容使用）；
    - citations: CitationItem 列表（新格式，供后续升级节点使用）；
    - retrieval_debug: RetrievalDebugTrace（新格式，供调试与排障使用）。
    """
    return {
        # 旧格式：LangChain Document 列表，下游 generate_node 用它构建 prompt 上下文
        "retrieved_docs": retrieved_docs,
        # 旧格式：检索生成的回答文本，下游 generate_node 直接拼入最终回答
        "draft_answer": payload.answer,
        # 旧格式：来源列表（dict），下游 generate_node 生成引用文本、grader_node 评估检索质量
        "sources": sources,
        # 新格式：结构化引用（CitationItem），带 chunk_id/section_path，供后续前端做原文溯源跳转
        "citations": payload.citations,
        # 新格式：检索调试追踪，记录 rewrite/RRF/rerank/fallback 各阶段信息，供排障与链路还原
        "retrieval_debug": payload.retrieval_debug,
    }
