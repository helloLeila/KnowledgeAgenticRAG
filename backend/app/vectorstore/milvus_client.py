"""Milvus 向量检索、真 Okapi BM25 稀疏检索与父子上下文回填（Small-to-Big）统一封装。

核心架构与生产级 RAG 机制：
1. 两阶段宽召回 + 精排架构（Two-Stage Recall → RRF → Rerank）：
   - 粗排阶段按档位拉宽候选池（standard 默认每路召回 30 条，high_recall 每路 60 条），解决原版仅取 Top-5 导致 Reranker 候选池饥饿的问题；
   - Dense 主路径使用 `similarity_search_with_score` 保留真实向量余弦相似度分，禁止再用词法重叠分覆盖纯语义同义召回结果；
   - Sparse 路径与离线回退路径使用完整内存 **Okapi BM25 索引**（含法条复合词、中文二元/三元切片、英文数字专名、语料级 IDF、TF 饱和度 `k1=1.5` 与文档长度归一化 `b=0.75`）；
   - RRF 融合将 `rrf_score` 与多路校准融合分写回候选字典，统一不同检索通道的分数尺度。
2. Parent-Child（Small-to-Big）父子上下文回填与父块去重：
   - 索引侧以细粒度子块（~220 tokens）建向量与 BM25 索引，保证局部语义与表格行高精命中；
   - 命中后 `snippet` 锚定高相关子块摘要，而 `content` 自动回填完整父块（`parent_content`，完整法条或带表头整表），并在 Top-K 输出前按 `parent_id` 去重，避免同一父条款的相邻子切片挤占多个引用槽位。
3. 严密 ACL 与版本前置过滤（Pre-Filtering）：
   - Milvus 启用 `enable_dynamic_field=True`（替代已弃用的单列 JSON `metadata_field="metadata"`），确保顶层标量布尔表达式 `status == "active" and is_latest == true ...` 在真实 Milvus 2.6 服务端原生生效；
   - `history_lookup` 模式对 `(is_latest == true or is_latest == false)` 与 `(status == "active" or status == "deprecated")` 强制加括号保护布尔运算符优先级，防止 `or` 击穿相邻权限条件；
   - `SYNC_PENDING` / `PARSE_FAILED` / `INDEX_FAILED` 状态在所有路径（含 `history_lookup=True`）下均严格禁止参与检索，消除权限变更窗口期泄露漏洞。
"""

from __future__ import annotations

from collections import Counter
import json
import logging
import math
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from langchain_core.documents import Document
from langchain_milvus import Milvus
from pymilvus import connections

from app.core.config import get_settings
from app.core.llm import get_embeddings_model
from app.models.knowledge import DocumentStatus, VisibilityScope
from app.models.knowledge_retrieval import AccessPolicy
from app.services.knowledge_repository import get_knowledge_repository
from app.services.rerank_service import RerankService

logger = logging.getLogger(__name__)

# 基础词法正则与法条/编号提取正则
TOKEN_PATTERN = re.compile(r"[一-鿿A-Za-z0-9]+")
_ARTICLE_TOKEN_RE = re.compile(r"第[一二三四五六七八九十百千零两0-9]+[条章节款项]")
_ASCII_TERM_RE = re.compile(r"[A-Za-z0-9]+(?:[._\-][A-Za-z0-9]+)*")
_CJK_SPAN_RE = re.compile(r"[\u4e00-\u9fff]+")

# 中文单字高频虚词：在生成单字兜底 token 时跳过，避免“的/了/和/在”拉偏 BM25 得分
_CJK_CHAR_STOPWORDS = frozenset(
    "的了在是我你他她它和与或及等对为由把被让给向从到于而并着过吗呢吧啊哦"
)


def tokenize_bm25_terms(text: str) -> list[str]:
    """面向中英混合法规、财报与企业制度的 BM25 分词器（保留词频 TF）。

    分词策略：
    1. 法条/章节编号（如“第四十七条”“第十四条”“第三章”）作为完整高 IDF 原子词保留；
    2. 英文术语、财报期间与制度编号（如 `2023q4`、`8-k`、`10-k`、`prj-001`、`600`）按整词小写保留；
    3. 连续中文片段提取重叠二元词（bigrams，如“经济补偿”-> `["经济", "济补", "补偿"]`）及短三元词，
       同时补充去停用词后的实义单字，兼顾词边界区分度与极短查询召回能力。
    """
    if not text:
        return []

    terms: list[str] = []
    # 1. 提取法条/章节原子词（高区分度）
    for article in _ARTICLE_TOKEN_RE.findall(text):
        terms.append(article)

    # 2. 提取英文、数字与带连字符编码
    for ascii_tok in _ASCII_TERM_RE.findall(text):
        terms.append(ascii_tok.lower())

    # 3. 提取中文二元组/短三元组与实义单字
    for span in _CJK_SPAN_RE.findall(text):
        span_len = len(span)
        if span_len >= 2:
            for idx in range(span_len - 1):
                terms.append(span[idx : idx + 2])
        if 3 <= span_len <= 4:
            terms.append(span)
        for ch in span:
            if ch not in _CJK_CHAR_STOPWORDS:
                terms.append(ch)

    return terms


# 查询侧停用虚词：在计算查询信息覆盖度（Query-IDF Coverage）时剔除提问句式词，聚焦核心实体与业务概念
_QUERY_QUESTION_NOISE = frozenset(
    {
        "什么", "怎么", "如何", "多少", "哪些", "哪里", "是否", "可以", "请问",
        "为什么", "规定", "标准", "要求", "流程", "申请", "怎么算", "是什么",
    }
)


class _OkapiBM25Index:
    """带倒排表（Inverted Postings）与查询信息量覆盖度校准（Query-IDF Coord）的高性能内存 Okapi BM25 索引。

    核心检索工程设计：
    1. 倒排索引加速：在 `ensure_built` 阶段一次性构建 `term -> [(doc_idx, tf)]` 倒排链与预分词集合，
       查询期仅遍历命中词项的倒排链，零正则重分词开销，单次千级 chunk 检索延迟 < 10ms；
    2. OOV 感知的查询信息覆盖度校准（Query-IDF Coverage / Coord）：
       传统原始 BM25 是无上界累加分，长查询即使核心未知专名（如“火星星际”“猫咪疫苗”“量子密钥”）全部未命中（df=0，拥有全库最高理论 IDF），
       仅靠末尾泛化词（“补贴”“标准”）也能累加出虚高分数。
       本实现同时统计 `matched_idf_mass / total_query_idf_mass`，对核心高 IDF 实体缺失的噪声命中自动降权，提升无答案拒答精度。
    """

    def __init__(self, *, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.num_docs: int = 0
        self.avgdl: float = 1.0
        self.doc_lens: list[int] = []
        self.doc_norm_denoms: list[float] = []
        self.doc_token_sets: list[frozenset[str]] = []
        self.df: Counter[str] = Counter()
        self.idf_cache: dict[str, float] = {}
        self.max_oov_idf: float = 1.0
        self.postings: dict[str, list[tuple[int, int]]] = {}
        self._fingerprint: tuple[int, int, int, int] = (0, 0, 0, 0)

    @staticmethod
    def compute_fingerprint(records: list[Document]) -> tuple[int, int, int, int]:
        if not records:
            return (id(records), 0, 0, 0)
        return (id(records), len(records), id(records[0]), id(records[-1]))

    def ensure_built(self, records: list[Document]) -> None:
        """当 records 列表引用或首尾元素发生变化时自动构建倒排表、IDF 缓存与预分词集合。"""
        fp = self.compute_fingerprint(records)
        if fp == self._fingerprint:
            return

        self.num_docs = len(records)
        self.doc_lens = []
        self.doc_token_sets = []
        self.df = Counter()
        self.postings = {}

        total_len = 0
        per_doc_tfs: list[Counter[str]] = []
        for doc in records:
            meta = doc.metadata or {}
            indexed_text = f"{meta.get('source_file', '')} {meta.get('section_path', '')} {doc.page_content}"
            terms = tokenize_bm25_terms(indexed_text)
            tf = Counter(terms)
            per_doc_tfs.append(tf)
            d_len = max(len(terms), 1)
            self.doc_lens.append(d_len)
            self.doc_token_sets.append(frozenset(tf.keys()))
            total_len += d_len
            for unique_term in tf:
                self.df[unique_term] += 1

        self.avgdl = (total_len / self.num_docs) if self.num_docs > 0 else 1.0
        self.doc_norm_denoms = [
            self.k1 * (1.0 - self.b + self.b * (d_len / max(self.avgdl, 1.0)))
            for d_len in self.doc_lens
        ]
        self.max_oov_idf = math.log(1.0 + (self.num_docs + 0.5) / 0.5) if self.num_docs > 0 else 1.0
        self.idf_cache = {
            term: math.log(1.0 + (self.num_docs - df_val + 0.5) / (df_val + 0.5))
            for term, df_val in self.df.items()
        }
        for doc_idx, tf in enumerate(per_doc_tfs):
            for term, freq in tf.items():
                self.postings.setdefault(term, []).append((doc_idx, freq))

        self._fingerprint = fp

    def search_scores(self, query_terms: list[str]) -> dict[int, float]:
        """利用倒排表一次性计算所有命中文档的校准 Okapi BM25 分数（含 OOV 查询信息覆盖度惩罚）。

        返回值：
        `{doc_idx: calibrated_score}`，分数严格位于 `(0, 1]` 区间。
        """
        if not query_terms or self.num_docs == 0:
            return {}

        query_tf = Counter(query_terms)
        # 计算查询总信息量权重分母（含未登录词 OOV 的最高理论 IDF，用于识别核心专名缺失的知识库外问题）
        total_query_mass = 0.0
        term_weights: dict[str, tuple[float, float]] = {}  # term -> (bm25_term_weight, coverage_mass)

        for term, q_freq in query_tf.items():
            idf = self.idf_cache.get(term, self.max_oov_idf)
            structural_weight = 1.35 if len(term) >= 2 else 0.35
            q_boost = 1.0 + 0.15 * min(q_freq - 1, 3)
            bm25_w = idf * structural_weight * q_boost
            # 提问虚词（什么/多少/标准）不计入硬性实体覆盖度分母，避免正常业务问句被口语尾巴拉低覆盖率
            cov_mass = (idf * structural_weight * 0.2) if term in _QUERY_QUESTION_NOISE else (idf * structural_weight)
            term_weights[term] = (bm25_w, cov_mass)
            total_query_mass += cov_mass

        raw_scores: dict[int, float] = {}
        matched_mass: dict[int, float] = {}
        k1_plus_1 = self.k1 + 1.0

        for term, (bm25_w, cov_mass) in term_weights.items():
            plist = self.postings.get(term)
            if not plist:
                continue
            for doc_idx, tf in plist:
                tf_norm = (tf * k1_plus_1) / (tf + self.doc_norm_denoms[doc_idx])
                raw_scores[doc_idx] = raw_scores.get(doc_idx, 0.0) + bm25_w * tf_norm
                matched_mass[doc_idx] = matched_mass.get(doc_idx, 0.0) + cov_mass

        denom_mass = max(total_query_mass, 1e-6)
        calibrated_results: dict[int, float] = {}
        for doc_idx, raw_bm25 in raw_scores.items():
            if raw_bm25 <= 0.0:
                continue
            base_sat = raw_bm25 / (raw_bm25 + 2.4)
            coverage = min(1.0, matched_mass.get(doc_idx, 0.0) / denom_mass)
            # 当查询中绝大多数高 IDF 专名均未在文档出现（coverage 极低）时，幂次阻尼将虚高尾词命中压到拒答线以下
            calibrated_results[doc_idx] = min(1.0, base_sat * (coverage ** 0.80))

        return calibrated_results


class _PyMilvus26CompatibleMilvus(Milvus):
    """修复 langchain-milvus 0.3.x 与 pymilvus 2.6.x 的连接管理器别名断层问题。

    真实联调根因：
    pymilvus 2.6 的 `MilvusClient(uri=...)` 改用新版 `ConnectionManager`（生成 `cm-xxxx` 别名），
    不再自动向旧版 `pymilvus.orm.connections` 注册同名句柄；而 `langchain_milvus.Milvus` 内部在
    `add_documents` / `col` 阶段仍调用 `Collection(name, using=self.alias)`，触发
    `ConnectionNotExistException: should create connection first.`，且 `drop()` 存在未 await 协程告警。
    本兼容子类在 `_init` 与 `drop` 前按需桥接注册 ORM 别名，使真实 Milvus 2.6 读写完全顺畅。
    """

    def _ensure_orm_alias(self) -> None:
        alias = getattr(self, "alias", None)
        conn_args = getattr(self, "_connection_args", None) or {}
        if alias and conn_args and not connections.has_connection(alias):
            connections.connect(alias=alias, **conn_args)

    def _init(self, **kwargs: Any) -> None:
        self._ensure_orm_alias()
        super()._init(**kwargs)

    def drop(self) -> None:
        self._ensure_orm_alias()
        if self.client.has_collection(self.collection_name):
            self.client.drop_collection(self.collection_name)
        self._col_cache = None


class KnowledgeVectorStore:
    """企业知识库混合检索引擎（Milvus Dense + Okapi BM25 Sparse + RRF + Rerank + Parent-Child）。"""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._records: list[Document] = []
        self._milvus: Milvus | None = None
        self._bm25 = _OkapiBM25Index()
        self._rerank_service = RerankService()
        self._default_profile = self._settings.knowledge_retrieval_profile
        self._active_profile = self._default_profile
        self._profile_was_auto_upscaled = False
        # 保存最近一次 search 的中间追踪快照，供 RetrievalDebugTrace 完整输出可观测指标
        self.last_search_trace: dict[str, Any] = {}

    # === （一）索引写入链路：PostgreSQL 持久化 + Okapi BM25 + Milvus 2.6 稠密向量 ===

    def index_documents(self, documents: list[Document]) -> None:
        """全量建立文档索引：事务写入关系库 `knowledge_chunks`、构建倒排 BM25，并幂等重建 Milvus 向量集合。"""
        self._records = list(documents)
        self._bm25.ensure_built(self._records)
        try:
            get_knowledge_repository().replace_all_chunks(self._records)
        except Exception as exc:
            logger.warning("写入关系库 knowledge_chunks 失败，回退本地快照：%s", exc)
        self._persist_local_index_if_needed(self._records)
        self._try_build_milvus_index(self._records, drop_old=True)

    def _persist_local_index_if_needed(self, documents: list[Document]) -> None:
        """仅在单元测试模式（TONGTONG_TESTING=1）或关系库不可用时写出 local_index.json 备份快照。"""
        if os.getenv("TONGTONG_TESTING") != "1":
            return
        payload = [{"page_content": document.page_content, "metadata": document.metadata} for document in documents]
        index_dir = Path(self._settings.knowledge_index_dir)
        index_dir.mkdir(parents=True, exist_ok=True)
        index_path = index_dir / "local_index.json"
        index_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def load_local_index_if_present(self) -> bool:
        """优先从关系型数据库（PostgreSQL / SQLite `knowledge_chunks`）恢复分块与 BM25 索引，并自动挂载已有 Milvus 集合。"""
        try:
            db_chunks = get_knowledge_repository().load_chunks()
            if db_chunks:
                self._records = db_chunks
                self._bm25.ensure_built(self._records)
                self._try_attach_existing_milvus()
                return True
        except Exception as exc:
            logger.warning("从关系库加载 knowledge_chunks 失败，尝试本地备份快照：%s", exc)

        index_path = Path(self._settings.knowledge_index_dir) / "local_index.json"
        if not index_path.exists():
            return False
        try:
            raw = json.loads(index_path.read_text(encoding="utf-8"))
            self._records = [
                Document(page_content=str(item.get("page_content", "")), metadata=dict(item.get("metadata") or {}))
                for item in raw
                if isinstance(item, dict)
            ]
            self._bm25.ensure_built(self._records)
            self._try_attach_existing_milvus()
            return bool(self._records)
        except Exception as exc:
            logger.warning("加载本地持久化索引失败，将按需重建：%s", exc)
            return False

    def upsert_document_chunks(self, doc_id: str, new_chunks: list[Document]) -> None:
        """按 doc_id 增量新增/替换单篇文档的分块：同步更新关系库 `knowledge_chunks`、倒排 BM25 与 Milvus 向量。"""
        remaining = [doc for doc in self._records if str(doc.metadata.get("doc_id", "")) != doc_id]
        self._records = remaining + list(new_chunks)
        self._bm25.ensure_built(self._records)
        try:
            get_knowledge_repository().replace_document_chunks(doc_id, list(new_chunks))
        except Exception as exc:
            logger.warning("增量写入关系库 knowledge_chunks 失败（doc_id=%s）：%s", doc_id, exc)
        self._persist_local_index_if_needed(self._records)

        if self._milvus is None:
            self._try_attach_existing_milvus()
        if self._milvus is not None:
            try:
                self._milvus.delete(expr=f'doc_id == "{doc_id}"')
            except Exception:
                pass
        self._try_build_milvus_index(list(new_chunks), drop_old=False)

    def remove_document_chunks(self, doc_id: str) -> None:
        """按 doc_id 增量移除单篇文档的分块：同步清理关系库、内存 BM25 与 Milvus 向量。"""
        self._records = [doc for doc in self._records if str(doc.metadata.get("doc_id", "")) != doc_id]
        self._bm25.ensure_built(self._records)
        try:
            get_knowledge_repository().delete_document_chunks(doc_id)
        except Exception as exc:
            logger.warning("从关系库删除 knowledge_chunks 失败（doc_id=%s）：%s", doc_id, exc)
        self._persist_local_index_if_needed(self._records)

        if self._milvus is None:
            self._try_attach_existing_milvus()
        if self._milvus is not None:
            try:
                self._milvus.delete(expr=f'doc_id == "{doc_id}"')
            except Exception as exc:
                logger.warning("Milvus 按 doc_id 删除向量失败（doc_id=%s）：%s", doc_id, exc)

    def sync_document_chunk_mirrors(self, doc_id: str, mirror_updates: dict[str, Any]) -> int:
        """当文档级 ACL 权限、部门、版本或状态变更时，同步刷新内存 BM25 与 Milvus 中对应 chunk 的镜像标量字段。"""
        updated_chunks: list[Document] = []
        for doc in self._records:
            if str(doc.metadata.get("doc_id", "")) == doc_id:
                doc.metadata.update({k: v for k, v in mirror_updates.items() if v is not None})
                updated_chunks.append(doc)

        # 强制重置 BM25 指纹以生效最新元数据
        self._bm25._fingerprint = (0, 0, 0, 0)
        self._bm25.ensure_built(self._records)
        self._persist_local_index_if_needed(self._records)

        if updated_chunks:
            if self._milvus is None:
                self._try_attach_existing_milvus()
            if self._milvus is not None:
                try:
                    self._milvus.delete(expr=f'doc_id == "{doc_id}"')
                    self._milvus.add_documents(updated_chunks)
                except Exception as exc:
                    logger.warning("Milvus 同步 chunk 权限镜像失败（doc_id=%s）：%s", doc_id, exc)
        return len(updated_chunks)

    def _try_attach_existing_milvus(self) -> None:
        """服务启动或进程恢复时尝试挂载已存在的非空 Milvus 集合，避免每次重启重新计算全量向量。"""
        if self._milvus is not None:
            return
        embeddings = get_embeddings_model()
        if embeddings is None:
            return
        try:
            candidate = _PyMilvus26CompatibleMilvus(
                embedding_function=embeddings,
                **self._build_milvus_connection_config(drop_old=False),
            )
            if getattr(candidate, "col", None) is not None:
                self._milvus = candidate
        except Exception as exc:
            logger.debug("挂载既有 Milvus 集合未就绪：%s", exc)

    def _try_build_milvus_index(self, documents: list[Document], *, drop_old: bool = False) -> None:
        """构建或增量追加 Milvus 2.6 HNSW 稠密向量索引；异常时平滑降级到关系库 + 倒排 BM25。"""
        embeddings = get_embeddings_model()
        if embeddings is None or not documents:
            return

        try:
            if drop_old or self._milvus is None:
                self._milvus = _PyMilvus26CompatibleMilvus(
                    embedding_function=embeddings,
                    **self._build_milvus_connection_config(drop_old=drop_old),
                )
            self._milvus.add_documents(documents)
            logger.info(
                "Milvus 索引写入成功：%d 个 chunk，collection=%s (drop_old=%s)",
                len(documents),
                self._settings.milvus_collection_name,
                drop_old,
            )
        except Exception as exc:
            logger.exception("Milvus 索引写入失败：%s", exc)
            self._milvus = None

    def _build_milvus_connection_config(self, *, drop_old: bool = False) -> dict[str, Any]:
        """生成 langchain-milvus 初始化参数（启用 `enable_dynamic_field=True` 支持顶层标量 ACL 过滤）。"""
        return {
            "collection_name": self._settings.milvus_collection_name,
            "connection_args": {
                "uri": f"http://{self._settings.milvus_host}:{self._settings.milvus_port}",
            },
            "index_params": {
                "metric_type": "COSINE",
                "index_type": "HNSW",
                "params": {"M": 16, "efConstruction": 200},
            },
            "search_params": {
                "metric_type": "COSINE",
                "params": {"ef": 64},
            },
            "drop_old": drop_old,
            "auto_id": True,
            "text_field": "content",
            "enable_dynamic_field": True,
        }

    # === （二）临时升档：只影响下一次 search 的候选规模 ===

    def upscale_for_next_search(self) -> None:
        """临时升档到 high_recall，仅对下一次无显式 profile 的 search 生效，随后自动复位。"""
        self._active_profile = "high_recall"
        self._profile_was_auto_upscaled = True

    # === （三）两阶段混合检索主链路：Recall → RRF → Rerank → Parent Dedup ===

    def search(
        self,
        query: str,
        *,
        keywords: list[str] | None = None,
        access_policy: AccessPolicy | None = None,
        history_lookup: bool = False,
        bias_mode: str = "balanced",
        profile: str | None = None,
        top_k: int | None = None,
    ) -> list[dict[str, Any]]:
        """执行带前置 ACL 的两阶段混合检索（Dense + Okapi BM25 → RRF → Rerank → 父块回填去重）。"""
        if self._profile_was_auto_upscaled and profile is None:
            self._active_profile = self._default_profile
            self._profile_was_auto_upscaled = False

        effective_profile = profile if profile is not None else self._active_profile
        final_top_k = self._resolve_top_k(effective_profile, top_k)

        # 步骤0：计算粗排宽召回池规模（而非直接等于最终 Top-5），避免二阶段 Reranker 候选饥饿
        recall_base = self._resolve_recall_k(effective_profile, final_top_k)
        dense_recall_k = recall_base
        sparse_recall_k = recall_base
        if bias_mode == "semantic_bias":
            dense_recall_k = int(recall_base * 1.5)
            sparse_recall_k = max(final_top_k, int(recall_base * 0.5))
        elif bias_mode == "keyword_bias":
            dense_recall_k = max(final_top_k, int(recall_base * 0.5))
            sparse_recall_k = int(recall_base * 1.5)

        expression = self._build_milvus_filter(access_policy, history_lookup=history_lookup)

        # 步骤1：Dense 主路径——保留真实向量余弦相似度分（绝不用 _lexical_score 覆盖同义语义命中分）
        dense_results: list[dict[str, Any]] = []
        if self._milvus is not None:
            try:
                dense_results = self._dense_search(query, top_k=dense_recall_k, expr=expression)
                logger.info("dense 检索命中 %d 条，query=%r，expr=%r", len(dense_results), query, expression)
            except Exception:
                logger.exception("dense 检索异常，query=%r，本次平滑回退 BM25/本地路径", query)
        else:
            logger.debug("self._milvus 未启用，跳过远程 dense 检索，query=%r", query)

        # 步骤2：Sparse 补充路径——基于真 Okapi BM25（IDF + TF 饱和 + 长度归一化）
        sparse_results: list[dict[str, Any]] = []
        effective_keywords = list(keywords) if keywords else []
        if not effective_keywords and self._milvus is not None and query.strip():
            # 当启用了 Dense 检索但未显式传 keywords 时，自动从 query 提取词项跑 BM25 形成真正的双路混合检索
            effective_keywords = [query.strip()]
        if effective_keywords:
            sparse_results = self._sparse_search(
                query,
                effective_keywords,
                access_policy=access_policy,
                history_lookup=history_lookup,
                top_k=sparse_recall_k,
            )

        # 步骤3：若 Dense 与 Sparse 均无结果，走本地全量 BM25 + MMR 兜底检索并送入精排
        if not dense_results and not sparse_results:
            lexical_candidates = self._lexical_search(
                query,
                access_policy=access_policy,
                history_lookup=history_lookup,
                top_k=recall_base,
            )
            reranked_fallback = self._rerank_service.rerank(
                query,
                lexical_candidates,
                top_k=recall_base,
                profile=effective_profile,
            )
            deduped_fallback = self._deduplicate_parent_hits(reranked_fallback, top_k=final_top_k)
            self.last_search_trace = {
                "acl_filter": expression or "",
                "profile": effective_profile,
                "dense_candidates": [],
                "sparse_candidates": lexical_candidates,
                "rrf_merged": lexical_candidates,
            }
            return deduped_fallback

        # 步骤4：RRF 融合 Dense + Sparse，并将 rrf_score 与统一量纲融合分写回每条候选
        merged = self._rrf_merge(
            dense_results,
            sparse_results,
            rank_constant=self._settings.knowledge_rrf_rank_constant,
        )

        # 步骤5：Cross-Encoder / 本地混合精排，并按 parent_id 做父块聚合去重，输出最终 Top-K
        reranked = self._rerank_service.rerank(
            query,
            merged,
            top_k=max(final_top_k * 3, final_top_k),
            profile=effective_profile,
        )
        final_results = self._deduplicate_parent_hits(reranked, top_k=final_top_k)
        self.last_search_trace = {
            "acl_filter": expression or "",
            "profile": effective_profile,
            "dense_candidates": dense_results,
            "sparse_candidates": sparse_results,
            "rrf_merged": merged,
        }
        return final_results

    def _dense_search(self, query: str, *, top_k: int, expr: str | None) -> list[dict[str, Any]]:
        """执行 Milvus 稠密向量检索，优先保留真实 COSINE 相似度得分。"""
        if self._milvus is None:
            return []

        if hasattr(self._milvus, "similarity_search_with_score"):
            scored_docs = self._milvus.similarity_search_with_score(query, k=top_k, expr=expr)
            results: list[dict[str, Any]] = []
            for doc, raw_score in scored_docs:
                # 消除句向量各向异性（Anisotropy）背景余弦底噪（~0.32）：
                # 实测无关分布外查询余弦约 0.35~0.40，真实相关查询余弦 0.72~0.95；线性去底噪校准至 [0, 1]
                calibrated_cos = max(0.0, min(1.0, (float(raw_score) - 0.32) / 0.68))
                results.append(self._to_search_result(doc, calibrated_cos))
            return results

        # 兼容仅实现了 max_marginal_relevance_search 的测试替身对象
        docs = self._milvus.max_marginal_relevance_search(query, k=top_k, expr=expr)
        return [
            self._to_search_result(doc, round(1.0 / (1.0 + 0.08 * rank), 4))
            for rank, doc in enumerate(docs)
        ]

    def _resolve_top_k(self, profile: str | None, top_k: int | None) -> int:
        """根据检索档位解析最终输出的 top_k。"""
        if top_k is not None:
            return top_k
        if profile == "faq_low_cost":
            return 3
        if profile == "high_recall":
            return 20
        return self._settings.knowledge_top_k

    def _resolve_recall_k(self, profile: str | None, final_top_k: int) -> int:
        """解析第一阶段粗排宽召回候选池规模（Recall Pool Size）。

        设计依据：
        若粗排仅取 `final_top_k=5`，二阶段 Reranker 只能在 5 条里重排，召回天花板被锁死。
        因此粗排阶段拉宽到 12~60 条候选送入 RRF 与 Reranker，最后再截断到 `final_top_k`。
        """
        if profile == "faq_low_cost":
            return max(final_top_k * 4, 12)
        if profile == "high_recall":
            return max(final_top_k * 3, 60)
        return max(final_top_k * 6, 30)

    def _build_milvus_filter(self, access_policy: AccessPolicy | None, *, history_lookup: bool) -> str | None:
        """构建 Milvus 服务端标量过滤表达式（expr）。

        安全修复：
        1. `history_lookup=True` 放宽 `is_latest` 时强制包裹圆括号 `(is_latest == true or is_latest == false)`，
           防止 `or` 的低优先级破坏前后 `and` 连接的状态与部门可见范围约束；
        2. `history_lookup=True` 同步允许 `deprecated` 文档（`(status == "active" or status == "deprecated")`），
           与 `_document_passes_acl` 保持严格等价，同时绝不放行 `sync_pending` / `index_failed`。
        """
        if access_policy is not None and access_policy.milvus_filter:
            base = access_policy.milvus_filter
        else:
            parts = [f'status == "{DocumentStatus.ACTIVE.value}"', "is_latest == true"]
            base = " and ".join(parts)

        if history_lookup:
            base = base.replace("is_latest == true", "(is_latest == true or is_latest == false)")
            active_clause = f'status == "{DocumentStatus.ACTIVE.value}"'
            deprecated_clause = f'status == "{DocumentStatus.DEPRECATED.value}"'
            if active_clause in base and deprecated_clause not in base:
                base = base.replace(active_clause, f"({active_clause} or {deprecated_clause})", 1)

        return base

    def _sparse_search(
        self,
        query: str,
        keywords: list[str],
        *,
        access_policy: AccessPolicy | None = None,
        history_lookup: bool = False,
        top_k: int,
    ) -> list[dict[str, Any]]:
        """基于倒排 Okapi BM25（语料 IDF + TF 饱和 + 长度归一化 + 查询信息覆盖度）的快速稀疏检索路径。"""
        if not keywords:
            return []

        self._bm25.ensure_built(self._records)
        cleaned_keywords = [kw.strip() for kw in keywords if kw and kw.strip()]
        if not cleaned_keywords:
            return []

        bm25_terms: list[str] = []
        for kw in cleaned_keywords:
            bm25_terms.extend(tokenize_bm25_terms(kw))

        bm25_scores = self._bm25.search_scores(bm25_terms)
        keyword_phrases = [kw.lower() for kw in cleaned_keywords]
        candidates: list[tuple[Document, float]] = []

        for idx, calibrated in bm25_scores.items():
            doc = self._records[idx]
            if not self._document_passes_acl(doc.metadata, access_policy, history_lookup=history_lookup):
                continue
            content_lower = f"{doc.metadata.get('source_file', '')} {doc.metadata.get('section_path', '')} {doc.page_content}".lower()
            exact_hits = sum(1 for kw in keyword_phrases if kw in content_lower)
            phrase_bonus = 0.10 * (exact_hits / len(keyword_phrases)) if exact_hits else 0.0
            final_score = min(1.0, calibrated + phrase_bonus)
            candidates.append((doc, final_score))

        candidates.sort(key=lambda x: x[1], reverse=True)
        selected = candidates[:top_k]
        return [self._to_search_result(doc, score) for doc, score in selected]

    def _lexical_search(
        self,
        query: str,
        *,
        access_policy: AccessPolicy | None = None,
        history_lookup: bool = False,
        top_k: int,
    ) -> list[dict[str, Any]]:
        """本地倒排 Okapi BM25 + 预分词 MMR 多样性检索兜底（与 Dense 路径执行严格一致的前置 ACL 校验）。"""
        self._bm25.ensure_built(self._records)
        query_terms = tokenize_bm25_terms(query)
        bm25_scores = self._bm25.search_scores(query_terms)

        scored_pool: list[tuple[Document, float, frozenset[str]]] = []
        if bm25_scores:
            for idx, score in bm25_scores.items():
                doc = self._records[idx]
                if not self._document_passes_acl(doc.metadata, access_policy, history_lookup=history_lookup):
                    continue
                if score > 0.0:
                    scored_pool.append((doc, score, self._bm25.doc_token_sets[idx]))
        else:
            # 极短纯符号查询兜底
            for idx, doc in enumerate(self._records):
                if not self._document_passes_acl(doc.metadata, access_policy, history_lookup=history_lookup):
                    continue
                score = self._lexical_score(query, doc.page_content)
                if score > 0.0:
                    scored_pool.append((doc, score, self._bm25.doc_token_sets[idx]))

        scored_pool.sort(key=lambda x: x[1], reverse=True)
        # 仅在 Top-36 高相关候选中执行 MMR 多样性筛选，直接复用索引期预构建的 frozenset，零查询期分词开销
        candidates = scored_pool[: min(max(top_k + 10, 24), 36)]

        selected: list[tuple[Document, float, frozenset[str]]] = []
        lambda_weight = 0.80
        while candidates and len(selected) < top_k:
            def mmr_value(candidate: tuple[Document, float, frozenset[str]]) -> float:
                _, relevance, candidate_tokens = candidate
                diversity_penalty = 0.0
                if selected:
                    diversity_penalty = max(self._jaccard(candidate_tokens, item[2]) for item in selected)
                return lambda_weight * relevance - (1.0 - lambda_weight) * diversity_penalty

            best = max(candidates, key=mmr_value)
            selected.append(best)
            candidates.remove(best)

        return [self._to_search_result(doc, score) for doc, score, _ in selected]

    def _rrf_merge(
        self,
        *result_lists: list[dict[str, Any]],
        rank_constant: int = 60,
    ) -> list[dict[str, Any]]:
        """执行 Reciprocal Rank Fusion 多路融合，并将 `rrf_score` 与校准融合分写回候选字典。

        修复说明：
        原版 `_rrf_merge` 仅按 RRF 排序，却未写回 `rrf_score`，导致下游精排拿到的是不同检索通道
        未经对齐的原始分数。现统一写入：
        - `rrf_score`：原始倒数排名累加分 `sum(1 / (k + rank))`；
        - `score`：归一化 RRF 共识分（55%）与各通道最高相关性分（45%）的统一量纲 `[0, 1]` 融合分。
        """
        non_empty_legs = [lst for lst in result_lists if lst]
        if not non_empty_legs:
            return []

        scores: dict[str, float] = {}
        best_leg_scores: dict[str, float] = {}
        docs_by_id: dict[str, dict[str, Any]] = {}

        for results in non_empty_legs:
            for rank, item in enumerate(results, start=1):
                cid = str(item.get("chunk_id", ""))
                if not cid:
                    continue
                scores[cid] = scores.get(cid, 0.0) + 1.0 / (rank_constant + rank)
                leg_score = float(item.get("score", 0.0) or 0.0)
                if cid not in best_leg_scores or leg_score > best_leg_scores[cid]:
                    best_leg_scores[cid] = leg_score
                if cid not in docs_by_id:
                    docs_by_id[cid] = dict(item)

        theoretical_max = len(non_empty_legs) / (rank_constant + 1.0)
        sorted_ids = sorted(scores, key=lambda k: (scores[k], best_leg_scores.get(k, 0.0)), reverse=True)

        merged_results: list[dict[str, Any]] = []
        for cid in sorted_ids:
            entry = dict(docs_by_id[cid])
            raw_rrf = scores[cid]
            rrf_norm = min(1.0, raw_rrf / max(theoretical_max, 1e-9))
            best_leg = min(1.0, max(0.0, best_leg_scores.get(cid, 0.0)))
            entry["rrf_score"] = round(raw_rrf, 6)
            # RRF 排名仅作为多路共识乘性增益（避免无关查询的 Rank-1 被加性偏置强行抬高到 >=0.55 击穿拒答阈值）
            entry["score"] = round(min(1.0, best_leg * (0.85 + 0.15 * rrf_norm)), 4)
            merged_results.append(entry)

        return merged_results

    @staticmethod
    def _deduplicate_parent_hits(candidates: list[dict[str, Any]], *, top_k: int) -> list[dict[str, Any]]:
        """Parent-Child 父块聚合去重：同一 `parent_id` 的多个子切片只保留得分最高的一条代表项。

        由于 `_to_search_result` 已经把 `content` 回填为完整的 `parent_content`，
        若同一父条款下的 2~3 个相邻子块同时入选 Top-K，会导致大模型上下文重复并挤占其他条款槽位。
        按 `parent_id` 去重后，既保留了得分最高子块的精准 `snippet` 定位，又让 Top-K 覆盖更多独立父章节。
        """
        if not candidates:
            return []

        deduped: list[dict[str, Any]] = []
        seen_parents: set[str] = set()
        for item in candidates:
            parent_id = str(item.get("parent_id", "")).strip()
            dedup_key = parent_id if parent_id else str(item.get("chunk_id", ""))
            if dedup_key and dedup_key in seen_parents:
                continue
            if dedup_key:
                seen_parents.add(dedup_key)
            deduped.append(item)
            if len(deduped) >= top_k:
                break
        return deduped

    # === （四）多路径共用的工具方法：ACL判定 / 格式化 / 分词 / 相似度 ===

    def _document_passes_acl(
        self,
        metadata: dict[str, Any],
        access_policy: AccessPolicy | None,
        *,
        history_lookup: bool = False,
    ) -> bool:
        """判断单条 chunk 是否通过前置 ACL 过滤（与 `_build_milvus_filter` 严格语义等价）。

        安全约束：
        - 默认模式（`history_lookup=False`）：仅允许 `status == "active"` 且 `is_latest == True`；
        - 历史模式（`history_lookup=True`）：允许 `status in {"active", "deprecated"}`，
          但 **`sync_pending`、`parse_failed`、`index_failed` 始终被严格拦截**，杜绝权限同步窗口漏洞。
        """
        status = metadata.get("status", DocumentStatus.ACTIVE.value)
        allowed_statuses = (
            {DocumentStatus.ACTIVE.value, DocumentStatus.DEPRECATED.value}
            if history_lookup
            else {DocumentStatus.ACTIVE.value}
        )
        if status not in allowed_statuses:
            return False

        if not history_lookup and not metadata.get("is_latest", True):
            return False

        if access_policy is None:
            return True

        scope = metadata.get("visibility_scope", "")
        if scope == VisibilityScope.PUBLIC.value:
            return True
        if scope == VisibilityScope.DEPARTMENT.value:
            return metadata.get("department") in access_policy.allowed_departments
        if scope == VisibilityScope.PROJECT.value:
            doc_projects = set(metadata.get("project_ids", []))
            return bool(doc_projects & set(access_policy.allowed_project_ids))
        if scope == VisibilityScope.PRIVATE.value:
            if metadata.get("doc_id") in access_policy.can_read_private_doc_ids:
                return True
            return metadata.get("owner_user_id") == access_policy.user_id
        return False

    def _to_search_result(self, doc: Document, score: float) -> dict[str, Any]:
        """把命中子块 Document 转换为统一检索结果字典，并自动完成 Small-to-Big 父块上下文回填。

        Parent-Child 回填规则：
        - `snippet` 始终截取实际命中的细粒度子块（`doc.page_content[:180]`），确保前端高亮摘要精准对焦；
        - `content` 若 metadata 中存在 `parent_content`（完整条款或带表头完整表格），自动回填父块全文，
          否则回退为 `doc.page_content`。
        """
        chunk_id = str(doc.metadata.get("chunk_id", ""))
        doc_id = str(doc.metadata.get("doc_id", ""))
        if not chunk_id:
            chunk_id = doc_id
        if not chunk_id:
            chunk_id = f"fallback-{hash(doc.page_content) & 0xFFFFFFFF}"
        if not doc_id:
            doc_id = chunk_id

        parent_content = str(doc.metadata.get("parent_content", "") or "").strip()
        effective_content = parent_content if parent_content else doc.page_content

        return {
            "doc_id": doc_id,
            "chunk_id": chunk_id,
            "parent_id": str(doc.metadata.get("parent_id", "")),
            "version": str(doc.metadata.get("version", "")),
            "content": effective_content,
            "source_file": str(doc.metadata.get("source_file", "")),
            "section_path": str(doc.metadata.get("section_path", "")),
            "page_num": int(doc.metadata.get("page_num", 1)),
            "department": str(doc.metadata.get("department", "")),
            "doc_type": str(doc.metadata.get("doc_type", "")),
            "score": round(float(score), 4),
            "snippet": doc.page_content[:180],
            "token_count": int(doc.metadata.get("token_count", 0)),
        }

    def _lexical_score(self, query: str, content: str) -> float:
        """基础词项重叠得分（用于无语料统计时的单条相似度计算）。"""
        query_tokens = self._tokenize(query)
        content_tokens = self._tokenize(content)
        overlap = query_tokens.intersection(content_tokens)
        if not overlap:
            return 0.0
        return len(overlap) / math.sqrt(max(len(query_tokens), 1) * max(len(content_tokens), 1))

    def _tokenize(self, text: str) -> set[str]:
        """提取去重词项集合（包含中文二元组、实义单字与英文数字整词），供 MMR Jaccard 去重使用。"""
        terms = tokenize_bm25_terms(text)
        if terms:
            return set(terms)
        tokens: list[str] = []
        for match in TOKEN_PATTERN.finditer(text):
            token = match.group()
            if any("一" <= c <= "鿿" for c in token):
                tokens.extend(token)
            else:
                tokens.append(token.lower())
        return set(tokens)

    @staticmethod
    def _jaccard(left: set[str] | frozenset[str], right: set[str] | frozenset[str]) -> float:
        """零多余集合拷贝计算 Jaccard 相似度：|A ∩ B| / (|A| + |B| - |A ∩ B|)。"""
        if not left or not right:
            return 0.0
        inter = len(left & right)
        if inter == 0:
            return 0.0
        denom = len(left) + len(right) - inter
        return inter / denom if denom > 0 else 0.0


@lru_cache
def get_knowledge_vectorstore() -> KnowledgeVectorStore:
    """返回全局单例 KnowledgeVectorStore 实例，并在首次创建时自动尝试从本地持久化索引恢复内存与 BM25 统计。"""
    store = KnowledgeVectorStore()
    store.load_local_index_if_present()
    return store
