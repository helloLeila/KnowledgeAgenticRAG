#!/usr/bin/env python3
"""Insert difficulty summary sections into key chapters."""

import re

FILE = "docs/superpowers/specs/2026-05-31-milvus-deep-dive.md"

# Chapter number -> difficulty summary markdown
difficulty_sections = {
    16: """
### ⚠️ 本章重难点

- **重点**：FLAT、HNSW、IVF_FLAT、IVF_PQ、IVF_SQ8 的适用场景差异。Cohere1M 基准中 HNSW 内存 3.24 GB、IVF_PQ 仅 0.375 GB，这个数量级差异是生产选型的核心依据。
- **难点**：IVF_PQ 的召回率（70-80%）是否可接受，取决于业务对精度的容忍度。如果不可接受，需要在 IVF_PQ 后加一层精确 rerank。
""",
    17: """
### ⚠️ 本章重难点

- **重点**：HNSW 的三个核心参数 M、efConstruction、ef 的物理含义。M=16 是内存和速度的平衡点；efConstruction=200 保证建图质量；ef=64 保证搜索召回。
- **难点**：HNSW 更新困难。频繁增删改的 Collection 不适合 HNSW，因为每次更新后图结构会退化，需要频繁重建。此时应考虑 IVF_PQ（建图快）。
""",
    18: """
### ⚠️ 本章重难点

- **重点**：IVF 的基本思想——先聚类再搜最近簇。nlist（簇数）和 nprobe（搜索簇数）的调参关系：`nprobe = nlist / 16`。
- **难点**：PQ 的 `m` 参数要求 `dim % m == 0`。如果 dim=768，m 可以取 16（768÷16=48），但不能取 7。这个约束在 Schema 设计时就要考虑。
""",
    22: """
### ⚠️ 本章重难点

- **重点**：标量过滤在向量搜索中的性能影响。2026 年研究表明，低选择性过滤（过滤后仍剩大量数据）时，IVF_FLAT 可能比 HNSW 更快。
- **难点**：混合搜索（dense + sparse）需要自行实现结果融合（如 RRF），Milvus 2.5+ 的原生 hybrid search 还在发展中。本项目选择在应用层做融合，而非依赖 Milvus 原生能力。
""",
    23: """
### ⚠️ 本章重难点

- **重点**：四种 Consistency Level 的延迟/吞吐量/新鲜度权衡。生产默认推荐 Bounded Staleness。
- **难点**：Milvus 2.6 早期版本的 Strong Consistency 在 Compaction 期间会超时（tsafe 推进被阻塞），需要升级到 2.6.x 后续版本。
""",
    24: """
### ⚠️ 本章重难点

- **重点**：RBAC 的核心是 User → Role → Privilege 三级关系。生产环境必须用专用用户（非 root）跑应用，遵循最小权限原则。
- **难点**：权限变更不立即生效时，可能是 Milvus 的权限缓存导致的，需要等待缓存过期或重启 Proxy。
""",
    26: """
### ⚠️ 本章重难点

- **重点**：连接超时排查四步法——客户端超时、服务端负载、etcd 健康、网络分区。生产环境 timeout 必须 ≥30 秒。
- **难点**：Load Collection 卡死的原因往往不是"Collection 太大"，而是 etcd schema 版本未初始化（`current schema version 0`）。此时需要滚动重启 QueryCoord/QueryNode。
""",
    27: """
### ⚠️ 本章重难点

- **重点**：Dimension mismatch 是 2026 年最常见的 Milvus 开发者错误。Schema 的 dim 一旦创建不可更改。
- **难点**：解决方案不是"改 dim"，而是预先设计兼容策略——新模型支持 Matryoshka 时截断到原维度，不支持时只能重建 Collection。
""",
    28: """
### ⚠️ 本章重难点

- **重点**：版本对齐——升级 Milvus Server 时必须同步升级 pymilvus SDK，否则会出现序列化错误或 Schema 解析失败。
- **难点**：Milvus 2.5 → 2.6 的动态字段兼容性问题（`the length of valid_data of field($meta) is wrong`），需要升级到 2.6.13+ 修复。
""",
    33: """
### ⚠️ 本章重难点

- **重点**：三条检索路径（dense/sparse/本地回退）必须复用同一套 ACL 逻辑。`_build_milvus_filter` 生成 Milvus expr，`_document_passes_acl` 做本地过滤，两者语义必须完全一致。
- **难点**：history_lookup 模式下两套实现的同步问题——dense 路径用字符串替换修改 expr，本地路径用条件跳过绕过检查。修改其中一方时必须同步修改另一方，否则会出现 history_lookup 模式下两套路径行为不一致的漏洞。
""",
    34: """
### ⚠️ 本章重难点

- **重点**：RRF 融合用排名而非原始得分，天然消除 dense（余弦相似度）和 sparse（关键词命中比例）的尺度差异。rank_constant=60 使排名差异的影响平滑。
- **难点**：调优是一条依赖链——chunk_size 影响 Embedding 质量，top_k 影响候选规模，bias_mode 调整 dense/sparse 比例，rerank_input_max 影响最终排序精度。一次只动一个参数，改后跑 A/B 测试。
""",
}

with open(FILE, "r", encoding="utf-8") as f:
    content = f.read()

for chapter_num, section_md in difficulty_sections.items():
    # Find the chapter heading
    pattern = rf"(## 第{chapter_num}章：.+?\n)(.+?)(?=\n## 第{chapter_num + 1}章：|\n---\n\n## 第|### 本章测试题|\Z)"

    # Simpler approach: insert before "### 本章测试题" in each target chapter
    heading = f"## 第{chapter_num}章："

    # Find the position of the test question section in this chapter
    # We look for "### 本章测试题" after the chapter heading
    idx = content.find(heading)
    if idx == -1:
        print(f"Chapter {chapter_num} not found")
        continue

    # Find the next occurrence of "### 本章测试题" after this chapter heading
    test_idx = content.find("### 本章测试题", idx)
    if test_idx == -1:
        print(f"Test section not found in chapter {chapter_num}")
        continue

    # Insert before the test section
    content = content[:test_idx] + section_md.lstrip() + "\n" + content[test_idx:]
    print(f"Inserted difficulty section into chapter {chapter_num}")

with open(FILE, "w", encoding="utf-8") as f:
    f.write(content)

print("Done!")
