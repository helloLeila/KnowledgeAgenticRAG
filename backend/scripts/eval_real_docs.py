#!/usr/bin/env python3
"""基于真实公开文档库的离线检索与权限评测脚本。

执行完整闭环：
1. 在隔离目录加载 `backend/data/real_docs/manifest.json` 并构建真实 chunk 索引；
2. 逐条运行 `backend/evaluation/real_doc_golden.jsonl`（覆盖 public/department/version/ACL/unanswerable）；
3. 输出可复现的 JSON 指标与 Markdown 评测报告。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import get_settings
from app.core.security import CurrentUser
from app.services.access_policy_service import resolve_access_policy
from app.services.knowledge_ingestion_service import KnowledgeIngestionService
from app.services.knowledge_repository import get_knowledge_repository
from app.vectorstore.milvus_client import get_knowledge_vectorstore

DEFAULT_MANIFEST = BACKEND_ROOT / "data" / "real_docs" / "manifest.json"
DEFAULT_GOLDEN = BACKEND_ROOT / "evaluation" / "real_doc_golden.jsonl"
DEFAULT_ISOLATED_DIR = BACKEND_ROOT / "data" / "real_docs_index"
DEFAULT_REPORT = REPO_ROOT / "docs" / "evaluation" / "2026-12-18-real-doc-baseline.md"


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(len(ordered) * p))
    return round(ordered[idx], 2)


def run_evaluation(
    manifest_path: Path = DEFAULT_MANIFEST,
    golden_path: Path = DEFAULT_GOLDEN,
    isolated_dir: Path = DEFAULT_ISOLATED_DIR,
    top_k: int = 5,
    unanswerable_score_threshold: float = 0.25,
    use_live_db: bool = True,
) -> dict:
    settings = get_settings()
    if not use_live_db:
        isolated_dir.mkdir(parents=True, exist_ok=True)
        index_dir = isolated_dir / "index"
        index_dir.mkdir(parents=True, exist_ok=True)
        settings.business_db_backend = "sqlite"
        settings.business_db_path = isolated_dir / "eval_knowledge.db"
        settings.knowledge_metadata_path = isolated_dir / "knowledge_metadata.json"
        settings.knowledge_index_dir = index_dir
    get_knowledge_repository.cache_clear()
    get_knowledge_vectorstore.cache_clear()

    ingestion = KnowledgeIngestionService()
    ingest_stats = ingestion.ingest_from_manifest(manifest_path, persist_index=True)
    repo = get_knowledge_repository()
    all_metadata = repo.list_documents()
    vectorstore = get_knowledge_vectorstore()

    cases = [
        json.loads(line)
        for line in golden_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    answerable_total = 0
    recall_at_5_hits = 0
    mrr_sum = 0.0
    version_violations = 0
    acl_leaks = 0
    unanswerable_total = 0
    unanswerable_rejected = 0
    latencies_ms: list[float] = []
    per_category: dict[str, dict[str, int]] = {}
    failures: list[dict] = []

    for case in cases:
        cat = case["category"]
        cat_stat = per_category.setdefault(cat, {"total": 0, "passed": 0})
        cat_stat["total"] += 1

        user_raw = case["user"]
        user = CurrentUser(
            sub=user_raw["user_id"],
            username=user_raw["username"],
            name=user_raw["name"],
            role=user_raw["role"],
            department=user_raw["department"],
        )
        policy = resolve_access_policy(user, all_documents=all_metadata, history_lookup=False)

        t0 = time.perf_counter()
        hits = vectorstore.search(case["query"], access_policy=policy, top_k=top_k)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        latencies_ms.append(elapsed_ms)

        hit_doc_ids = [str(item.get("doc_id", "")) for item in hits]
        expected_docs = set(case.get("expected_doc_ids", []))
        forbidden_docs = set(case.get("forbidden_doc_ids", []))

        leaked = [did for did in hit_doc_ids if did in forbidden_docs]
        passed = True

        if cat == "acl_security":
            if leaked:
                acl_leaks += len(leaked)
                passed = False
        elif cat == "unanswerable":
            unanswerable_total += 1
            top_score = float(hits[0].get("score", 0.0)) if hits else 0.0
            if not hits or top_score < unanswerable_score_threshold:
                unanswerable_rejected += 1
            else:
                passed = False
        else:
            answerable_total += 1
            if leaked:
                version_violations += len(leaked)
                passed = False
            first_rank = next((idx for idx, did in enumerate(hit_doc_ids, start=1) if did in expected_docs), None)
            if first_rank is not None:
                recall_at_5_hits += 1
                mrr_sum += 1.0 / first_rank
            else:
                passed = False

        if passed:
            cat_stat["passed"] += 1
        else:
            failures.append(
                {
                    "id": case["id"],
                    "category": cat,
                    "query": case["query"],
                    "expected_doc_ids": list(expected_docs),
                    "forbidden_doc_ids": list(forbidden_docs),
                    "hit_doc_ids": hit_doc_ids,
                    "top_score": float(hits[0].get("score", 0.0)) if hits else 0.0,
                }
            )

    recall_at_5 = round(recall_at_5_hits / answerable_total, 4) if answerable_total else 0.0
    mrr_at_5 = round(mrr_sum / answerable_total, 4) if answerable_total else 0.0
    rejection_rate = round(unanswerable_rejected / unanswerable_total, 4) if unanswerable_total else 0.0

    milvus_entities = 0
    if vectorstore._milvus is not None and getattr(vectorstore._milvus, "col", None) is not None:
        try:
            vectorstore._milvus.col.flush()  # type: ignore[union-attr]
            milvus_entities = int(vectorstore._milvus.col.num_entities)  # type: ignore[union-attr]
        except Exception:
            pass

    vec_mode = (
        f"milvus_hybrid_dense_bm25 (postgres={repo.backend_name}, milvus_entities={milvus_entities})"
        if vectorstore._milvus is not None
        else f"bm25_relational ({repo.backend_name})"
    )

    return {
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "vectorstore_mode": vec_mode,
        "ingest_stats": ingest_stats,
        "summary": {
            "total_cases": len(cases),
            "answerable_cases": answerable_total,
            "recall_at_5": recall_at_5,
            "mrr_at_5": mrr_at_5,
            "version_violations": version_violations,
            "acl_leaks": acl_leaks,
            "unanswerable_cases": unanswerable_total,
            "unanswerable_rejection_rate": rejection_rate,
            "latency_p50_ms": _percentile(latencies_ms, 0.50),
            "latency_p95_ms": _percentile(latencies_ms, 0.95),
        },
        "per_category": per_category,
        "failures": failures,
    }


def render_markdown_report(result: dict) -> str:
    s = result["summary"]
    ins = result["ingest_stats"]
    lines = [
        "# 真实公开文档检索与 ACL 评测基线报告",
        "",
        f"- **评测时间（UTC）**：`{result['evaluated_at']}`",
        f"- **检索后端模式**：`{result['vectorstore_mode']}`",
        f"- **真实文档数**：`{ins['indexed_docs']}` 份（active={ins['by_status'].get('active', 0)}，deprecated={ins['by_status'].get('deprecated', 0)}）",
        f"- **实际入库 Chunk 数**：`{ins['total_chunks']}`（均值={ins['avg_chunks_per_doc']}/篇，P50={ins['p50_chunks_per_doc']}，P95={ins['p95_chunks_per_doc']}）",
        f"- **ACL 分布**：`{json.dumps(ins['by_scope'], ensure_ascii=False)}`",
        "",
        "## 核心指标汇总",
        "",
        "| 指标 | 实测值 | 说明 |",
        "| :--- | :---: | :--- |",
        f"| **Recall@5（可答题）** | `{s['recall_at_5']:.2%}` | 覆盖 {s['answerable_cases']} 道真实法规与财报 PDF 题 |",
        f"| **MRR@5（可答题）** | `{s['mrr_at_5']:.4f}` | 衡量首个正确真实文档的排序位置 |",
        f"| **版本违规命中数** | `{s['version_violations']}` | 默认检索命中 `deprecated` / `is_latest=false` 旧版次数（目标：0） |",
        f"| **ACL 越权泄露次数** | `{s['acl_leaks']}` | 跨部门/私有文档越权攻击命中次数（目标：0） |",
        f"| **无答案拒答率** | `{s['unanswerable_rejection_rate']:.2%}` | 覆盖 {s['unanswerable_cases']} 道知识库外问题（低分/空召回判定） |",
        f"| **检索延迟 P50 / P95** | `{s['latency_p50_ms']} ms / {s['latency_p95_ms']} ms` | 单机本地实测检索耗时 |",
        "",
        "## 分组通过情况",
        "",
        "| 评测分组 | 通过 / 总数 |",
        "| :--- | :---: |",
    ]
    for cat, stat in result["per_category"].items():
        lines.append(f"| `{cat}` | `{stat['passed']} / {stat['total']}` |")

    lines.extend(["", "## 失败样例明细", ""])
    if not result["failures"]:
        lines.append("无失败样例。")
    else:
        for fail in result["failures"]:
            lines.append(
                f"- **{fail['id']}** (`{fail['category']}`): {fail['query']} | "
                f"expected=`{fail['expected_doc_ids']}` | hit=`{fail['hit_doc_ids']}` | top_score=`{fail['top_score']}`"
            )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="运行真实公开文档检索与 ACL 基线评测")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--golden", type=Path, default=DEFAULT_GOLDEN)
    parser.add_argument("--isolated-dir", type=Path, default=DEFAULT_ISOLATED_DIR)
    parser.add_argument("--report-out", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()

    result = run_evaluation(
        manifest_path=args.manifest,
        golden_path=args.golden,
        isolated_dir=args.isolated_dir,
        top_k=args.top_k,
    )
    args.report_out.parent.mkdir(parents=True, exist_ok=True)
    args.report_out.write_text(render_markdown_report(result), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    print(f"Report written to: {args.report_out}")


if __name__ == "__main__":
    main()
