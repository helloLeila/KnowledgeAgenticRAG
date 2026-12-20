"""RAG 链与检索器。

本模块是企业 RAG 检索链路的编排入口，对应 RAG 流程中的
"Rewrite → ACL → Hybrid Retrieval → RRF → Rerank → Grounded Answer" 阶段。

上下游关联：
- 上游调用方：knowledge_rag_node（backend/app/nodes/knowledge_rag_node.py）
  在 LangGraph 工作流中调用 run_rag_chain 获取检索结果；
- 上游依赖服务：
  - QueryRewriteService（backend/app/services/query_rewrite_service.py）：查询改写；
  - AccessPolicyResolver（backend/app/services/access_policy_service.py）：ACL 解析；
  - KnowledgeVectorStore（backend/app/vectorstore/milvus_client.py）：hybrid retrieval；
- 下游消费方：generate_node（backend/app/nodes/generate_node.py）使用检索到的 chunk
  构建带引用的回答；grader_node（backend/app/nodes/grader_node.py）对检索结果做相关性评分。

兼容说明：
run_rag_chain 保留旧接口签名与返回格式，作为 knowledge_rag_node 的兼容层；
新链路核心逻辑封装在 run_retrieval_pipeline 中，返回 KnowledgeAnswerPayload，
供后续 API 路由和节点直接消费。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import re
import time
from typing import Any

from langchain_core.documents import Document
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.retrievers import BaseRetriever
from langchain_core.runnables import RunnablePassthrough
from pydantic import PrivateAttr

from app.core.llm import get_chat_model, get_utility_chat_model
from app.core.security import CurrentUser
from app.models.knowledge_retrieval import (
    CitationItem,
    KnowledgeAnswerPayload,
    QueryRewriteResult,
    RetrievalDebugTrace,
    RetrievalProfile,
)
from app.services.access_policy_service import resolve_access_policy
from app.services.knowledge_service import get_knowledge_service
from app.services.query_rewrite_service import (
    QueryRewriteService,
    build_offline_hyde_passage,
    is_hyde_eligible,
)
from app.services.retrieval_audit_service import (
    _mask_sensitive_query,
    get_retrieval_audit_service,
)
from app.services.retrieval_debug_service import RetrievalDebugService
from app.vectorstore.milvus_client import (
    KnowledgeVectorStore,
    get_knowledge_vectorstore,
    tokenize_bm25_terms,
)


class KnowledgeRetriever(BaseRetriever):
    """封装知识库服务，供 LCEL 使用。

    保留作为兼容层，后续 Commit 46-50 节点整合阶段将评估是否完全迁移到
    run_retrieval_pipeline。当前仍被 run_rag_chain 内部部分路径使用。
    """

    department: str | None = None
    doc_type: str | None = None
    _service = PrivateAttr()

    def __init__(self, *, department: str | None = None, doc_type: str | None = None) -> None:
        super().__init__(department=department, doc_type=doc_type)
        self._service = get_knowledge_service()

    def _get_relevant_documents(self, query: str, *, run_manager=None) -> list[Document]:
        results = self._service.search(query, department=self.department, doc_type=self.doc_type)
        return [
            Document(
                page_content=str(item["content"]),
                metadata={
                    "doc_id": item["doc_id"],
                    "source_file": item["source_file"],
                    "page_num": item["page_num"],
                    "department": item["department"],
                    "doc_type": item["doc_type"],
                    "score": item["score"],
                },
            )
            for item in results
        ]

    async def _aget_relevant_documents(self, query: str, *, run_manager=None) -> list[Document]:
        return self._get_relevant_documents(query, run_manager=run_manager)


def format_documents(documents: list[Document]) -> str:
    """把文档格式化为可读上下文。"""
    return "\n\n".join(
        f"[{doc.metadata.get('source_file')} 第{doc.metadata.get('page_num')}段] {doc.page_content}" for doc in documents
    )


# 历史版本查询意图关键词
_HISTORY_LOOKUP_KEYWORDS = {
    "旧版本", "历史版本", "作废制度", "旧规则", "过期制度",
    "deprecated", "已过期", "已作废", "v1.0", "v2.0", "2023年", "2024年",
}


def _detect_history_lookup(query: str) -> bool:
    """检测用户查询是否包含历史版本/旧制度查询意图。

    当用户明确询问旧版本、作废制度、过期规则等内容时，系统自动开启
    history_lookup 模式，放宽 is_latest 和 deprecated 过滤，允许命中历史数据。

    参数：
    - query: 用户原始查询字符串。

    返回值：
    True 表示命中历史版本意图，应开启 history_lookup；
    False 表示未命中，使用默认过滤（只检索最新 active 文档）。
    """
    lowered = query.lower()
    for keyword in _HISTORY_LOOKUP_KEYWORDS:
        if keyword.lower() in lowered:
            return True
    return False


def _build_citations(candidates: list[dict[str, Any]]) -> list[CitationItem]:
    """把检索候选打包为 CitationItem 列表。

    本函数位于 RAG 链路第 4 步（Citation 打包），上游由 Hybrid Retrieval
    （KnowledgeVectorStore.search）输出的候选 dict 列表驱动；下游把 CitationItem
    列表写入 KnowledgeAnswerPayload.citations，供 generate_node 构建带引用回答
    以及前端溯源展示使用。

    字段映射规则：
    - doc_id / chunk_id / source_file / section_path / snippet 直接透传；
    - version 暂留空，待后续接入文档版本系统后填充；
    - 所有字段强制转 str，防止 Milvus 或本地回退路径返回非字符串类型。

    参数：
    - candidates: 经 RRF 融合与 rerank 后的 Top-K 候选，每条为 dict。

    返回值：
    CitationItem 列表，顺序与 candidates 一致（即rerank后的排序）。
    """
    citations: list[CitationItem] = []
    for c in candidates:
        citations.append(
            CitationItem(
                doc_id=str(c.get("doc_id", "")),
                chunk_id=str(c.get("chunk_id", "")),
                source_file=str(c.get("source_file", "")),
                section_path=str(c.get("section_path", "")),
                version=str(c.get("version", "")),
                snippet=str(c.get("snippet", "")),
            )
        )
    return citations


def _build_context_chunks(candidates: list[dict[str, Any]]) -> list[str]:
    """把候选转为带引用标记的上下文片段，供 Grounded Answer prompt 使用。

    本函数位于 RAG 链路第 5 步（Grounded Answer）的 prompt 拼装环节，
    上游接收 rerank 后的 Top-K 候选（通常取前 5 条），下游把拼接结果送入
    ChatPromptTemplate 的 context 变量，供 LLM 生成带依据的回答。

    引用格式规则：
    - 候选存在 section_path 时，引用标记为 `[source_file section_path]`；
    - section_path 为空或缺失时，回退为 `[source_file · 第N片段]`，
      其中 N 为候选在列表中的 1-based 序号，确保 LLM 仍能定位来源；
    - 内容字段优先取 "content"，缺失时取 "snippet"，再缺失时留空。

    参数：
    - candidates: 经 rerank 后的候选列表，已按相关性降序排列。

    返回值：
    字符串片段列表，每条可直接拼入 prompt。
    """
    chunks: list[str] = []
    for i, c in enumerate(candidates, start=1):
        src = str(c.get("source_file", ""))
        sec = str(c.get("section_path", ""))
        if sec:
            ref = f"[{src} {sec}]"
        else:
            ref = f"[{src} · 第{i}片段]"
        content = str(c.get("content", c.get("snippet", "")))
        chunks.append(f"{ref} {content}")
    return chunks


async def _generate_hyde_passage(query: str, keywords: list[str] | None = None) -> str:
    """生成 HyDE（Hypothetical Document Embeddings）假设制度片段，用于弥合口语提问与正式条文的语义鸿沟。

    - 在线模式：优先调用轻量级 `get_utility_chat_model` 生成 60~120 字的规范条文式假设段落（严格限时 2.5s，绝不占用主生成模型）；
    - 离线/超时降级：自动回退到 `build_offline_hyde_passage` 领域专业同义术语扩展。
    """
    utility_llm = get_utility_chat_model(temperature=0.1, tags=["hyde_generator"])
    if utility_llm is not None:
        try:
            prompt = ChatPromptTemplate.from_messages(
                [
                    (
                        "system",
                        "你是企业制度与法规检索扩写器。请针对用户问题写出一段 60~120 字的假设性正式制度或法条原文表述，"
                        "只输出条文正文，包含核心专业术语，不要寒暄或解释。",
                    ),
                    ("human", "{question}"),
                ]
            )
            chain = prompt | utility_llm | StrOutputParser()
            generated = await asyncio.wait_for(chain.ainvoke({"question": query}), timeout=2.5)
            cleaned = (generated or "").strip()
            if cleaned:
                return cleaned
        except Exception:
            pass
    return build_offline_hyde_passage(query, keywords)


def _is_high_confidence_candidates(
    candidates: list[dict[str, Any]],
    *,
    min_count: int = 3,
    min_top_score: float = 0.28,
    single_chunk_high_score: float = 0.52,
    min_substantive_chars: int = 25,
) -> bool:
    """基于「Top-1 精排相关性得分 + 条款实质长度」的双门控置信度判定。

    修复原版 `len(candidates) < 3` 硬砍条数的两大缺陷：
    1. 若某份精准的短制度全篇只有 1~2 个 chunk，但 Top-1 精排分 >= 0.52 且正文具备完整条款长度（>= 25 字），
       应判定为高置信度，不再误杀拒答；
    2. 若凑够了 >= 3 条弱相关噪声 chunk，但 Top-1 精排分 < 0.28，必须拦下判定为低置信度。
    """
    if not candidates:
        return False
    top = candidates[0]
    top_score = float(top.get("rerank_score", top.get("score", 0.0)) or 0.0)
    if top_score < min_top_score:
        return False
    if len(candidates) >= min_count:
        return True
    top_text = str(top.get("content") or top.get("snippet") or "").strip()
    return top_score >= single_chunk_high_score and len(top_text) >= min_substantive_chars


def _detect_acl_blocked_doc_ids(
    vs: KnowledgeVectorStore,
    query: str,
    access_policy: Any,
    *,
    keywords: list[str] | None = None,
    history_lookup: bool,
) -> list[str]:
    """识别本轮查询中在无 ACL 限制下可命中、但因不满足当前用户 ACL 权限而被前置拦截的文档 ID 列表，写入安全审计表。

    工程鲁棒性设计：
    1. 先通过 `_mask_sensitive_query` 抹除手机号/身份证号/长工号等随机 PII 串（例如 `13812345678`），
       防止随机数字作为超高理论 IDF 的未登录词（OOV）在极小语料库（如单文档冷启动场景）中稀释核心业务词覆盖度；
    2. 同时结合改写提取的业务 `keywords` 与倒排 BM25 检索，确保与主检索路径的召回口径严格一致。
    """
    if access_policy is None or not vs._records:
        return []
    try:
        vs._bm25.ensure_built(vs._records)
        sanitized_query = _mask_sensitive_query(query)
        # 剔除紧跟脱敏星号前的提示噪声词（如“手机号***********”），聚焦真实业务检索意图
        sanitized_query = re.sub(r"(?:手机号|电话|身份证号?|工号)\s*\*+", " ", sanitized_query)
        q_terms = tokenize_bm25_terms(sanitized_query) or tokenize_bm25_terms(query)
        if keywords:
            for kw in keywords:
                q_terms.extend(tokenize_bm25_terms(_mask_sensitive_query(kw)))

        raw_hits = vs._bm25.search_scores(q_terms)
        # 在极小冷启动语料（<=10 个分块，如仅刚上传 1 篇表格文档）下，同一文档多子块共享词项会压低语料 IDF，自适应放宽审计命中下限
        min_audit_score = 0.12 if vs._bm25.num_docs <= 10 else 0.20

        blocked: list[str] = []
        seen: set[str] = set()
        for doc_idx, score in sorted(raw_hits.items(), key=lambda x: x[1], reverse=True)[:25]:
            if score < min_audit_score:
                continue
            meta = vs._records[doc_idx].metadata or {}
            if not vs._document_passes_acl(meta, access_policy, history_lookup=history_lookup):
                did = str(meta.get("doc_id", "")).strip()
                if did and did not in seen:
                    seen.add(did)
                    blocked.append(did)
        return blocked
    except Exception as exc:
        logging.getLogger(__name__).debug("ACL 拦截审计检测异常：%s", exc)
        return []


async def run_retrieval_pipeline(
    query: str,
    *,
    user: CurrentUser | None = None,
    vectorstore: KnowledgeVectorStore | None = None,
    history_lookup: bool = False,
    generate_answer: bool = True,
    client_ip: str = "",
) -> KnowledgeAnswerPayload:
    """执行企业 RAG 检索链路。

    本函数是新的检索链路核心入口，按以下顺序执行：
    1. Query Rewrite：调用 QueryRewriteService 做轻量改写与关键词提取；
    2. ACL：调用 resolve_access_policy 把用户上下文转为统一过滤条件；
    3. Hybrid Retrieval：调用 KnowledgeVectorStore.search 执行 dense+sparse 检索、
       RRF 融合与 rerank 精排；
    4. Citation 打包：调用 _build_citations 把候选 chunk 转为 CitationItem 列表；
    5. Grounded Answer：调用 _build_context_chunks 拼 prompt，调用 LLM 生成带依据回答；
    6. Debug Trace：把各阶段结果写入 RetrievalDebugTrace，供排障使用。

    参数说明：
    - query: 用户原始查询字符串；
    - user: 当前用户上下文，用于 ACL 解析。为 None 时使用开放策略；
    - vectorstore: 外部传入的 KnowledgeVectorStore 实例，用于测试注入。
      为 None 时新建实例（生产环境需先完成索引加载）；
    - history_lookup: 是否开启历史版本查询模式，默认 False。

    返回值：
    KnowledgeAnswerPayload，包含 answer、citations、retrieval_debug，
    供下游节点和 API 路由统一消费。
    """
    # 1. Query Rewrite
    request_started_iso = datetime.now(timezone.utc).isoformat()
    pipeline_t0 = time.perf_counter()
    rewrite_service = QueryRewriteService()
    rewrite_result = rewrite_service.rewrite(query)

    # 自动检测历史版本查询意图：若用户明确询问旧版本/作废制度，开启 history_lookup
    if not history_lookup:
        history_lookup = _detect_history_lookup(query)

    # 2. ACL（传入全量 metadata，确保 hr_admin / knowledge_admin 可正确解析 private 文档列表）
    all_docs = get_knowledge_service().list_documents() if user is not None else None
    access_policy = resolve_access_policy(user, all_documents=all_docs) if user is not None else None

    # 3. Hybrid Retrieval + Fallback（默认复用全局单例，避免新建空实例丢失内存/本地索引）
    vs = vectorstore or get_knowledge_vectorstore()

    def _execute_search(rewrite: QueryRewriteResult) -> list[dict[str, Any]]:
        """封装单次检索调用，供 fallback 阶段复用。"""
        return vs.search(
            rewrite.rewritten_query or query,
            keywords=rewrite.keywords or None,
            access_policy=access_policy,
            history_lookup=history_lookup,
        )

    candidates = _execute_search(rewrite_result)
    fallback_triggered = ""
    low_recall_threshold = 5

    # Fallback 1：rewrite retry
    if len(candidates) < low_recall_threshold and rewrite_service.should_retry(rewrite_result, len(candidates)):
        rewrite_result = rewrite_service.rewrite(query, retry_count=rewrite_result.retry_count + 1)
        candidates = _execute_search(rewrite_result)
        fallback_triggered = "rewrite_retry"

    # Fallback 2：升档（只升级 1 档 retrieval profile）
    if len(candidates) < low_recall_threshold:
        vs.upscale_for_next_search()
        candidates = _execute_search(rewrite_result)
        fallback_triggered = "upscale"

    # Fallback 3：真 HyDE 二次检索（生成假设条文 / 领域术语扩写 -> 二次检索 -> 与首轮结果 RRF 融合并按原 query 重排）
    if len(candidates) < low_recall_threshold and is_hyde_eligible(query):
        hyde_passage = await _generate_hyde_passage(query, rewrite_result.keywords)
        if hyde_passage and hyde_passage.strip() != (rewrite_result.rewritten_query or query).strip():
            hyde_rewrite = rewrite_service.rewrite(hyde_passage, retry_count=1)
            hyde_candidates = vs.search(
                hyde_passage,
                keywords=hyde_rewrite.keywords or rewrite_result.keywords or None,
                access_policy=access_policy,
                history_lookup=history_lookup,
            )
            if hyde_candidates:
                fused_hyde = vs._rrf_merge(candidates, hyde_candidates) if candidates else hyde_candidates
                reranked_hyde = vs._rerank_service.rerank(query, fused_hyde)
                candidates = vs._deduplicate_parent_hits(
                    reranked_hyde,
                    top_k=vs._resolve_top_k(None, None),
                )
        fallback_triggered = "hyde"

    # 4. Citation 打包
    citations = _build_citations(candidates)

    # 5. Grounded Answer（双门控置信度判定：兼顾精准短制度与噪声拦截）
    # 当由 LangGraph knowledge_rag_node 调用时传 generate_answer=False，跳过此处同步非流式主模型生成，
    # 避免一次问答串行触发两次主模型全文生成（检索层 + generate_node 流式层）。
    high_confidence = _is_high_confidence_candidates(candidates)
    answer = ""
    if generate_answer:
        if high_confidence:
            context_chunks = _build_context_chunks(candidates[:5])
            context = "\n\n".join(context_chunks)

            llm = get_chat_model(temperature=0.1, tags=["rag_answer"])
            if llm is not None:
                prompt = ChatPromptTemplate.from_template(
                    "你是企业知识库助手。请只依据给定上下文回答。\n\n问题：{question}\n\n上下文：\n{context}"
                )
                chain = prompt | llm | StrOutputParser()
                answer = await chain.ainvoke({"question": query, "context": context})
        elif candidates:
            answer = "找到少量相关内容，但信息不足以给出准确回答，建议联系相关部门确认。"
        else:
            answer = "暂无相关资料，请尝试换一种方式提问。"

    # 6. Debug Trace + 安全审计持久化（把原本悬空的 RetrievalDebugService 与 RetrievalAuditService 正式闭环）
    trace_snapshot = getattr(vs, "last_search_trace", {}) or {}
    debug = RetrievalDebugService().build_trace(
        original_query=query,
        rewritten_query=rewrite_result.rewritten_query,
        acl_filter=str(trace_snapshot.get("acl_filter", access_policy.milvus_filter if access_policy else "")),
        profile=RetrievalProfile.STANDARD,
        dense_candidates=list(trace_snapshot.get("dense_candidates", []))[:10],
        sparse_candidates=list(trace_snapshot.get("sparse_candidates", []))[:10],
        rrf_merged=list(trace_snapshot.get("rrf_merged", []))[:10],
        reranked_top=candidates,
        low_recall=len(candidates) < low_recall_threshold,
        low_confidence=not high_confidence,
        rewrite_retry_count=rewrite_result.retry_count,
        fallback_triggered=fallback_triggered,
        history_lookup=history_lookup,
    )

    if user is not None:
        elapsed_ms = round((time.perf_counter() - pipeline_t0) * 1000.0, 2)
        matched_ids = list(dict.fromkeys(str(c.doc_id) for c in citations if c.doc_id))
        blocked_ids = _detect_acl_blocked_doc_ids(
            vs,
            rewrite_result.rewritten_query or query,
            access_policy,
            keywords=rewrite_result.keywords or None,
            history_lookup=history_lookup,
        )
        top_score = float(candidates[0].get("score", 0.0) or 0.0) if candidates else 0.0
        deny_reason = "acl_pre_filter_blocked" if (blocked_ids and not matched_ids) else (
            "partial_acl_filtered" if blocked_ids else ""
        )
        get_retrieval_audit_service().log_access(
            user_id=user.user_id,
            user_roles=[user.role] if user.role else [],
            client_ip=client_ip,
            query=query,
            matched_doc_ids=matched_ids,
            blocked_doc_ids=blocked_ids,
            deny_reason=deny_reason,
            request_start=request_started_iso,
            request_end=datetime.now(timezone.utc).isoformat(),
            persist=True,
            fallback_triggered=fallback_triggered,
            top_score=top_score,
            latency_ms=elapsed_ms,
        )

    return KnowledgeAnswerPayload(
        answer=answer,
        citations=citations,
        retrieval_debug=debug,
    )


async def run_rag_chain(query: str, *, department: str | None = None, doc_type: str | None = None) -> dict[str, Any]:
    """执行 RAG 检索链（兼容层）。

    本函数保留旧接口签名，供 knowledge_rag_node 等上游节点调用。
    内部委托给 run_retrieval_pipeline，然后把 KnowledgeAnswerPayload 转回旧格式。

    参数：
    - query: 用户查询字符串；
    - department: 兼容旧参数，当前版本已纳入 ACL 统一处理，此处忽略；
    - doc_type: 兼容旧参数，当前版本已纳入 ACL 统一处理，此处忽略。

    返回值：
    旧格式 dict，包含 answer、documents、sources，供现有节点兼容消费。
    """
    payload = await run_retrieval_pipeline(query)

    # 把新格式的 citations 转回旧 sources 格式
    sources = [
        {
            "doc_id": c.doc_id,
            "source_file": c.source_file,
            "page_num": 1,
            "department": "",
            "score": 0.0,
            "snippet": c.snippet,
        }
        for c in payload.citations
    ]

    # 把 citations 转回旧 documents 格式
    documents = [
        Document(
            page_content=c.snippet,
            metadata={
                "doc_id": c.doc_id,
                "source_file": c.source_file,
                "page_num": 1,
                "department": "",
                "doc_type": "",
                "score": 0.0,
            },
        )
        for c in payload.citations
    ]

    return {
        "answer": payload.answer,
        "documents": documents,
        "sources": sources,
    }
