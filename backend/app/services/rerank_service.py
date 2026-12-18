"""重排服务（RerankService）。

生产化升级说明：
1. 支持真实 Cross-Encoder / HTTP 重排模型接入：
   - `dashscope`：阿里云百炼 `gte-rerank-v2` 精排接口；
   - `openai_compatible`：兼容 Cohere / Jina / HuggingFace TEI (`BAAI/bge-reranker-v2-m3`) / SiliconFlow 标准 `/rerank` 协议；
2. 无远程 Key 或离线环境自动启用「细粒度词项/二元组覆盖度 + 标题路径命中 + 原始 RRF 分数」混合精排，告别原版空排序；
3. 超时与故障优雅降级：远程重排超过 `rerank_timeout_seconds`（默认 3s）或返回 5xx 时，自动回退本地混合精排并标记 `rerank_degraded=True`，绝不阻塞主问答链路；
4. 完整可观测字段：分别保留 `rrf_score`（上游粗排分）、`rerank_score`（精排分）、`rerank_latency_ms`、`rerank_degraded`，便于离线消融对比与线上排障。
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)
_TERM_RE = re.compile(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9_.\-]+")
_DASHSCOPE_RERANK_URL = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"


def _extract_query_units(query: str) -> set[str]:
    """提取查询中的英文词、数字及中文二元字符切片（bigrams），用于离线细粒度字面精排。"""
    units: set[str] = set()
    lowered = query.lower().strip()
    for token in _TERM_RE.findall(lowered):
        if token.isascii():
            if len(token) >= 2:
                units.add(token)
        else:
            if len(token) <= 3:
                units.add(token)
            for idx in range(len(token) - 1):
                units.add(token[idx : idx + 2])
    return units


class RerankService:
    """RAG 二阶段精排服务（支持远程 Cross-Encoder API 与离线混合精排平滑降级）。"""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._default_top_k: int = self._settings.knowledge_rerank_top_k
        self._input_max: int = self._settings.knowledge_rerank_input_max
        self._input_high_recall_max: int = self._settings.knowledge_rerank_input_high_recall_max

    def _resolve_provider(self) -> tuple[str, str, str]:
        """解析生效的精排提供方，返回 (provider, api_url, api_key)。"""
        provider = (self._settings.rerank_provider or "auto").strip().lower()
        api_key = self._settings.rerank_api_key.strip()
        api_url = self._settings.rerank_api_url.strip()

        if provider in {"none", "lexical_hybrid"}:
            return provider, "", ""

        if provider == "dashscope":
            key = api_key or (self._settings.openai_api_key.strip() if "dashscope" in self._settings.openai_base_url else "")
            return ("dashscope", api_url or _DASHSCOPE_RERANK_URL, key) if key else ("lexical_hybrid", "", "")

        if provider == "openai_compatible":
            return ("openai_compatible", api_url, api_key) if api_url else ("lexical_hybrid", "", "")

        # auto 模式：显式配置了 rerank_api_url 则走兼容接口；配置了 DashScope Key 则走 gte-rerank
        if api_url and api_key:
            return "openai_compatible", api_url, api_key
        if api_key:
            return "dashscope", _DASHSCOPE_RERANK_URL, api_key
        return "lexical_hybrid", "", ""

    def rerank(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        *,
        top_k: int | None = None,
        profile: str | None = None,
    ) -> list[dict[str, Any]]:
        """对 RRF 融合后的候选列表执行精排，返回 Top-K 高置信片段。"""
        if not candidates:
            return []

        started = time.perf_counter()
        output_limit = top_k if top_k is not None else self._default_top_k
        input_limit = self._resolve_input_limit(profile)
        trimmed = [dict(item) for item in candidates[:input_limit]]

        provider, api_url, api_key = self._resolve_provider()
        degraded = False
        scores_by_idx: dict[int, float] | None = None

        if provider in {"dashscope", "openai_compatible"}:
            try:
                docs_text = [str(item.get("content") or item.get("snippet") or "") for item in trimmed]
                if provider == "dashscope":
                    scores_by_idx = self._call_dashscope_rerank(query, docs_text, api_url=api_url, api_key=api_key)
                else:
                    scores_by_idx = self._call_compatible_rerank(query, docs_text, api_url=api_url, api_key=api_key)
            except Exception as exc:
                degraded = True
                logger.warning("远程 Reranker 调用失败（provider=%s），已平滑降级本地混合精排：%s", provider, exc)

        if scores_by_idx is None:
            scores_by_idx = self._local_hybrid_scores(query, trimmed, pure_passthrough=(provider == "none"))

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        min_score = float(getattr(self._settings, "rerank_min_score", 0.0) or 0.0)

        enriched: list[dict[str, Any]] = []
        for idx, item in enumerate(trimmed):
            raw_rrf = float(item.get("score", 0.0) or 0.0)
            rerank_score = round(float(scores_by_idx.get(idx, raw_rrf)), 6)
            if min_score > 0.0 and rerank_score < min_score:
                continue
            item["rrf_score"] = raw_rrf
            item["rerank_score"] = rerank_score
            item["score"] = rerank_score
            item["rerank_provider"] = provider if not degraded else f"{provider}->lexical_hybrid"
            item["rerank_degraded"] = degraded
            item["rerank_latency_ms"] = elapsed_ms
            enriched.append(item)

        enriched.sort(key=lambda x: float(x.get("rerank_score", 0.0)), reverse=True)
        return enriched[:output_limit]

    def _call_dashscope_rerank(
        self,
        query: str,
        documents: list[str],
        *,
        api_url: str,
        api_key: str,
    ) -> dict[int, float]:
        """调用阿里云 DashScope gte-rerank 文本重排接口。"""
        payload = {
            "model": self._settings.rerank_model or "gte-rerank-v2",
            "input": {"query": query, "documents": documents},
            "parameters": {"top_n": len(documents), "return_documents": False},
        }
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        resp = httpx.post(api_url, json=payload, headers=headers, timeout=self._settings.rerank_timeout_seconds)
        resp.raise_for_status()
        results = resp.json().get("output", {}).get("results", [])
        return {int(r["index"]): float(r["relevance_score"]) for r in results if "index" in r}

    def _call_compatible_rerank(
        self,
        query: str,
        documents: list[str],
        *,
        api_url: str,
        api_key: str,
    ) -> dict[int, float]:
        """调用兼容 Cohere / TEI (`bge-reranker-v2-m3`) / Jina / SiliconFlow 的标准 `/rerank` 接口。"""
        payload = {
            "model": self._settings.rerank_model,
            "query": query,
            "documents": documents,
            "top_n": len(documents),
        }
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        resp = httpx.post(api_url, json=payload, headers=headers, timeout=self._settings.rerank_timeout_seconds)
        resp.raise_for_status()
        body = resp.json()
        results = body.get("results") if isinstance(body, dict) else body
        if not isinstance(results, list):
            raise ValueError("Invalid rerank response payload")
        return {
            int(r["index"]): float(r.get("relevance_score", r.get("score", 0.0)))
            for r in results
            if isinstance(r, dict) and "index" in r
        }

    def _local_hybrid_scores(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        *,
        pure_passthrough: bool = False,
    ) -> dict[int, float]:
        """离线二阶段混合精排：融合原始粗排得分（70%）+ 查询二元组/词项覆盖率（20%）+ 章节标题命中加权（10%）。"""
        if pure_passthrough:
            return {idx: float(item.get("score", 0.0) or 0.0) for idx, item in enumerate(candidates)}

        units = _extract_query_units(query)
        if not units:
            return {idx: float(item.get("score", 0.0) or 0.0) for idx, item in enumerate(candidates)}

        scores: dict[int, float] = {}
        for idx, item in enumerate(candidates):
            base = float(item.get("score", 0.0) or 0.0)
            body = str(item.get("content") or item.get("snippet") or "").lower()
            title_ctx = f"{item.get('source_file', '')} {item.get('section_path', '')}".lower()
            body_hits = sum(1 for u in units if u in body) / len(units)
            title_hits = sum(1 for u in units if u in title_ctx) / len(units)
            # 当上游存在细粒度区分分差时以粗排为主，当同分并列（如 RRF 相近）时由精确词项与标题覆盖拉开差距
            scores[idx] = 0.70 * base + 0.22 * body_hits + 0.08 * title_hits
        return scores

    def _resolve_input_limit(self, profile: str | None) -> int:
        if profile == "high_recall":
            return self._input_high_recall_max
        return self._input_max
