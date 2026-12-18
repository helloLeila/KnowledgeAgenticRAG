"""核心搜索与 RAG 引擎深度升级回归测试。

覆盖 6 项核心搜索与 RAG 修复：
1. 真 Okapi BM25 索引：语料级 IDF 区分度、法条复合词、中文二元组分词与文档长度归一化；
2. 两阶段宽召回池（Recall Pool >= 30）+ Milvus Dense 真实余弦分数保留（不因字面零重叠被打 0 分）+ RRF 分数写回；
3. Milvus `enable_dynamic_field=True`、历史模式括号布尔优先级保护、`SYNC_PENDING` 窗口期严禁检索；
4. Parent-Child（Small-to-Big）两级父子分块与跨块长表格表头自动注入、同父块聚合去重；
5. Grader 全文与真实得分对齐 + 企业内部制度未命中时阻断外发公网搜索引擎（防泄密与胡乱拼凑）；
6. 真 HyDE 二次检索融合（口语提问命中正式法条术语）+ 双门控置信度（放行高分短制度、拦截多条低分噪声）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from langchain_core.documents import Document

from app.chains.rag_chain import _is_high_confidence_candidates, run_retrieval_pipeline
from app.core.security import CurrentUser
from app.models.knowledge import DocumentStatus, VisibilityScope
from app.models.knowledge_retrieval import AccessPolicy, CitationItem
from app.nodes.generate_node import generate_node
from app.nodes.grader_node import grader_node, route_after_grade
from app.services.access_policy_service import chunk_should_be_visible, resolve_access_policy
from app.services.knowledge_ingestion_service import DocumentParser
from app.vectorstore.milvus_client import KnowledgeVectorStore


def test_true_bm25_idf_ranks_rare_statutory_term_above_frequent_boilerplate(tmp_path, monkeypatch) -> None:
    """真 BM25 验证：高 IDF 专名/法条（第四十七条、经济补偿）必须排在高频泛化废词（公司、规定）堆砌文档之前。"""
    vs = KnowledgeVectorStore()
    monkeypatch.setattr(vs._settings, "knowledge_index_dir", tmp_path / "idx_bm25")
    boilerplate_docs = [
        Document(
            page_content=f"公司管理规定总则第{i}段：公司员工应当遵守公司规定与公司日常管理要求。",
            metadata={"doc_id": f"noise-{i}", "chunk_id": f"noise-{i}-c1", "status": "active", "is_latest": True},
        )
        for i in range(12)
    ]
    target_doc = Document(
        page_content="第四十七条 经济补偿按劳动者在本单位工作的年限，每满一年支付一个月工资的标准向劳动者支付。",
        metadata={"doc_id": "law-47", "chunk_id": "law-47-c1", "status": "active", "is_latest": True},
    )
    vs.index_documents([*boilerplate_docs, target_doc])

    # 查询中同时包含高频泛化词（公司、规定）与低频核心专名（第四十七条、经济补偿）
    results = vs.search(
        "公司规定第四十七条经济补偿怎么算",
        keywords=["公司", "规定", "第四十七条", "经济补偿"],
        top_k=3,
    )
    assert results
    assert results[0]["doc_id"] == "law-47"


def test_dense_preserves_cosine_score_for_zero_overlap_synonyms_and_uses_wide_recall_pool() -> None:
    """Dense 向量检索必须拉宽粗排池（>=30）并保留真实余弦相似度分，不能用 0 分词法重叠覆盖同义语义命中。"""
    vs = KnowledgeVectorStore()
    captured_calls: list[dict[str, Any]] = []

    class FakeMilvus:
        def similarity_search_with_score(self, query: str, k: int = 4, expr: str | None = None):
            captured_calls.append({"query": query, "k": k, "expr": expr})
            # 字面与 query "薪资待遇" 零字符重合的纯同义句
            synonym_doc = Document(
                page_content="劳动报酬应当按月以货币形式足额发放给受雇人员。",
                metadata={
                    "doc_id": "syn-1",
                    "chunk_id": "syn-1-c1",
                    "source_file": "薪酬办法.md",
                    "status": "active",
                    "is_latest": True,
                },
            )
            return [(synonym_doc, 0.88)]

    vs._milvus = FakeMilvus()  # type: ignore[assignment]
    results = vs.search("薪资待遇", top_k=5)

    # 1. 粗排池必须拉宽到 >= 30，而不是仅取 top_k=5
    assert captured_calls and captured_calls[0]["k"] >= 30
    # 2. 字面零重叠的语义同义命中必须保留高分，且写回 rrf_score
    assert len(results) == 1
    assert results[0]["doc_id"] == "syn-1"
    assert results[0]["rrf_score"] > 0.0
    assert results[0]["score"] > 0.5


def test_milvus_dynamic_field_and_acl_parentheses_and_sync_pending_block() -> None:
    """Milvus 动态标量字段配置、history_lookup 括号布尔优先级保护、以及 sync_pending 零窗口期拦截。"""
    vs = KnowledgeVectorStore()
    conn_cfg = vs._build_milvus_connection_config()
    assert conn_cfg.get("enable_dynamic_field") is True
    assert "metadata_field" not in conn_cfg

    user = CurrentUser(sub="u-hr", username="hr1", name="HR", role="employee", department="HR")
    policy = resolve_access_policy(user, history_lookup=False)
    hist_expr = vs._build_milvus_filter(policy, history_lookup=True)
    assert hist_expr is not None
    # 必须用圆括号包裹 or 子句，防止击穿前后的 and 部门可见范围条件
    assert "(is_latest == true or is_latest == false)" in hist_expr
    assert '(status == "active" or status == "deprecated")' in hist_expr

    # sync_pending 无论常规检索还是历史检索都必须严格拦截
    sync_pending_meta = {
        "status": DocumentStatus.SYNC_PENDING.value,
        "is_latest": True,
        "visibility_scope": VisibilityScope.PUBLIC.value,
    }
    assert vs._document_passes_acl(sync_pending_meta, policy, history_lookup=False) is False
    assert vs._document_passes_acl(sync_pending_meta, policy, history_lookup=True) is False
    assert chunk_should_be_visible(sync_pending_meta, policy, user) is False


def test_parent_child_chunking_preserves_table_headers_and_expands_parent_with_dedup() -> None:
    """长 Markdown 表格切出多个子块时每块必须携带完整表头，检索命中后自动回填整张父表并按 parent_id 去重。"""
    parser = DocumentParser()
    header = "表1：全国城市差旅住宿报销上限标准\n| 城市名称 | 经理级住宿上限(元/晚) | 普通员工住宿上限(元/晚) | 餐补标准(元/天) |\n| --- | --- | --- | --- |"
    rows = [
        f"| 测试城市{i:02d} | {600 + i * 10} | {450 + i * 10} | 100 |"
        for i in range(1, 28)
    ]
    rows.append("| 深圳特区 | 850 | 650 | 120 |")
    full_md_table = header + "\n" + "\n".join(rows)

    raw_doc = Document(page_content=full_md_table, metadata={"page_num": 2, "section_path": "第三章 差旅标准表"})
    chunks = parser.split(
        [raw_doc],
        ["第三章 差旅标准表"],
        doc_id="travel-tbl",
        file_path=Path("差旅标准表.md"),
        department="Finance",
        doc_type="md",
        upload_time="2026-12-18T00:00:00Z",
        visibility_scope=VisibilityScope.PUBLIC.value,
    )

    # 1. 28 行表格应被切分为多个细粒度检索子块（> 1 个 child chunk）
    assert len(chunks) >= 2
    # 2. 每一个表格子块的开头都必须保留完整表头列名（绝不丢失表头）
    for ch in chunks:
        assert "| 城市名称 | 经理级住宿上限(元/晚) | 普通员工住宿上限(元/晚) | 餐补标准(元/天) |" in ch.page_content
        assert ch.metadata["parent_id"].startswith("travel-tbl-parent-")
        assert "| 深圳特区 | 850 | 650 | 120 |" in ch.metadata["parent_content"]

    # 3. 检索位于表格最末尾的“深圳特区”：snippet 对焦含深圳的子块，content 回填完整父表格，且同一父块不重复占位
    vs = KnowledgeVectorStore()
    vs._records = chunks
    hits = vs.search("深圳特区普通员工住宿上限是多少", keywords=["深圳特区", "普通员工住宿上限"], top_k=5)
    assert len(hits) == 1  # 多个子块同属一张父表，按 parent_id 去重后只占 1 个槽位
    assert "深圳特区" in hits[0]["content"]
    assert "测试城市01" in hits[0]["content"]  # 父块完整表格已回填
    assert "| 城市名称 |" in hits[0]["content"]


def test_grader_receives_full_parent_content_and_blocks_internal_query_leak_to_web_search(monkeypatch) -> None:
    """Grader 必须读取回填后的完整 content 与真实得分；企业内部问题未命中时严禁跳 web_search_node。"""
    captured_docs: list[list[dict[str, Any]]] = []

    class DummyGrade:
        relevant = True
        score = 0.86
        reason = "matched tail of parent clause"

    async def fake_grade(query: str, docs: list[dict[str, Any]]):
        captured_docs.append(docs)
        return DummyGrade()

    monkeypatch.setattr("app.nodes.grader_node.grade_retrieval", fake_grade)

    long_parent = ("前言说明。" * 50) + "【关键条款】研发序列年终绩效奖金封顶为4个月基本工资。"
    state = {
        "query": "研发序列年终绩效奖金封顶多少",
        "intent": "knowledge",
        "citations": [
            CitationItem(
                doc_id="hr-bonus",
                chunk_id="hr-bonus-chunk-2",
                source_file="薪酬绩效制度.md",
                snippet=long_parent[:180],
            )
        ],
        "sources": [
            {
                "doc_id": "hr-bonus",
                "chunk_id": "hr-bonus-chunk-2",
                "source_file": "薪酬绩效制度.md",
                "page_num": 5,
                "score": 0.86,
                "snippet": long_parent[:180],
                "content": long_parent,
            }
        ],
    }

    asyncio.run(grader_node(state))
    assert captured_docs
    assert "【关键条款】研发序列年终绩效奖金封顶为4个月基本工资" in captured_docs[0][0]["content"]
    assert captured_docs[0][0]["page_num"] == 5
    assert captured_docs[0][0]["score"] == 0.86

    # 当企业内部制度问题未命中（relevant=False）时，必须路由回 generate_node 受控拒答，绝不跳 web_search_node
    internal_miss_state = {
        "query": "我们公司研发部年终奖绩效系数是多少？",
        "intent": "knowledge",
        "relevant": False,
        "sources": [],
    }
    assert route_after_grade(internal_miss_state) == "generate_node"

    # 验证 generate_node 对内部未命中直接输出安全拒答，不调主 LLM 胡编
    streamed_tokens: list[str] = []

    class DummyStreamer:
        async def push_token(self, tok: str) -> None:
            streamed_tokens.append(tok)

    class DummyRuntime:
        class context:
            streamer = DummyStreamer()

    async def fail_if_llm_called(**kwargs):
        raise AssertionError("internal KB miss must not invoke main LLM without evidence")

    monkeypatch.setattr("app.nodes.generate_node.stream_final_answer", fail_if_llm_called)
    out = asyncio.run(generate_node(internal_miss_state, DummyRuntime()))
    assert "未将该问题外发至公网搜索" in out["final_answer"]
    assert "".join(streamed_tokens) == out["final_answer"]


def test_real_hyde_second_pass_recalls_statutory_terminology_and_dual_gate_confidence(tmp_path, monkeypatch) -> None:
    """口语提问（“被炒鱿鱼怎么赔钱” + “离职”）在首轮低召回后触发真 HyDE 二次检索，成功召回正式法条术语文档。"""
    vs = KnowledgeVectorStore()
    monkeypatch.setattr(vs._settings, "knowledge_index_dir", tmp_path / "idx_hyde")
    vs.index_documents(
        [
            Document(
                page_content="用人单位违法解除劳动合同的，应当依照经济补偿标准的二倍向劳动者支付赔偿金，按工作年限计算。",
                metadata={
                    "doc_id": "labor-comp",
                    "chunk_id": "labor-comp-c1",
                    "source_file": "劳动合同法摘录.md",
                    "section_path": "第四章 解除与终止",
                    "status": "active",
                    "is_latest": True,
                },
            )
        ]
    )

    # 口语词“辞退/离职”与正文“解除劳动合同/经济补偿”字面几乎无重合，依靠重试同义扩展 + 真 HyDE 二次检索召回
    payload = asyncio.run(run_retrieval_pipeline("离职被辞退怎么拿赔偿", vectorstore=vs, generate_answer=False))
    assert payload.citations
    assert payload.citations[0].doc_id == "labor-comp"
    assert payload.retrieval_debug.fallback_triggered == "hyde"

    # 双门控置信度验证：1 条高分实质长条款 -> 高置信度；3 条极低分噪声 -> 低置信度
    assert _is_high_confidence_candidates(
        [{"score": 0.72, "rerank_score": 0.72, "content": "工作日延时加班满2小时发放30元餐补，周末加班满4小时发放50元餐补。"}]
    ) is True
    assert _is_high_confidence_candidates(
        [
            {"score": 0.12, "rerank_score": 0.12, "content": "无关噪声段落一"},
            {"score": 0.11, "rerank_score": 0.11, "content": "无关噪声段落二"},
            {"score": 0.10, "rerank_score": 0.10, "content": "无关噪声段落三"},
        ]
    ) is False
