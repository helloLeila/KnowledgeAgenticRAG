#!/usr/bin/env python3
"""Add glossary index at the beginning and end of the document."""

FILE = "docs/superpowers/specs/2026-05-31-milvus-deep-dive.md"

glossary = """
---

## 专业术语总索引

> 按类别组织，方便快速查阅。每个术语标注了首次出现的章节。

### 架构与组件

| 术语 | 英文全称 | 缩写 | 首次出现 |
|---|---|---|---|
| 向量数据库 | Vector Database | Vector DB | 第2章 |
| 访问层 | Access Layer | — | 第5章 |
| 协调层 | Coordinator Service | — | 第5章 |
| 流式节点 | Streaming Node | — | 第5章 |
| 查询节点 | Query Node | — | 第5章 |
| 数据节点 | Data Node | — | 第5章 |
| 元数据存储 | Meta Storage | — | 第5章 |
| 对象存储 | Object Storage | — | 第5章 |
| 写前日志 | Write-Ahead Log | WAL | 第5章 |

### 索引与算法

| 术语 | 英文全称 | 缩写 | 首次出现 |
|---|---|---|---|
| 近似最近邻搜索 | Approximate Nearest Neighbor Search | ANN Search | 第2章 |
| 分层导航小世界 | Hierarchical Navigable Small World | HNSW | 第16章 |
| 倒排文件索引 | Inverted File Index | IVF | 第16章 |
| 乘积量化 | Product Quantization | PQ | 第16章 |
| 标量量化 | Scalar Quantization | SQ / SQ8 | 第16章 |
| 暴力搜索 | Brute Force / FLAT | FLAT | 第16章 |
| 磁盘优化近似最近邻 | Disk-optimized Approximate Nearest Neighbor | DISKANN | 第16章 |
| GPU 加速倒排文件 | GPU-accelerated Inverted File Index | GPU_IVF | 第16章 |
| 最大边际相关性 | Maximal Marginal Relevance | MMR | 第31章 |
| 倒数排名融合 | Reciprocal Rank Fusion | RRF | 第34章 |

### 度量与搜索

| 术语 | 英文全称 | 缩写 | 首次出现 |
|---|---|---|---|
| 余弦相似度 | Cosine Similarity | COSINE | 第16章 |
| 欧氏距离 | Euclidean Distance / L2 Distance | L2 | 第16章 |
| 内积 | Inner Product | IP | 第16章 |
| 海明距离 | Hamming Distance | HAMMING | 第20章 |
| 杰卡德距离 | Jaccard Distance | JACCARD | 第20章 |
| BM25 评分 | Best Match 25 | BM25 | 第20章 |

### 一致性与权限

| 术语 | 英文全称 | 缩写 | 首次出现 |
|---|---|---|---|
| 强一致性 | Strong Consistency | — | 第23章 |
| 有界旧值 | Bounded Staleness | — | 第23章 |
| 会话一致性 | Session Consistency | — | 第23章 |
| 最终一致性 | Eventual Consistency | — | 第23章 |
| 基于角色的访问控制 | Role-Based Access Control | RBAC | 第24章 |
| 访问控制列表 | Access Control List | ACL | 第31章 |
| 时间戳服务器 | Timestamp Oracle | TSO | 第7章 |

### 数据存储

| 术语 | 英文全称 | 缩写 | 首次出现 |
|---|---|---|---|
| 增长中数据段 | Growing Segment | — | 第10章 |
| 密封数据段 | Sealed Segment | — | 第10章 |
| 分片 | Shard | — | 第10章 |
| 分区 | Partition | — | 第25章 |

### 项目专有

| 术语 | 说明 | 首次出现 |
|---|---|---|
| KnowledgeVectorStore | 本项目的 Milvus 封装类，实现三副本容错 | 第31章 |
| AccessPolicy | 统一访问策略对象，包含 milvus_filter 字段 | 第31章 |
| AccessPolicyResolver | 把用户上下文解析为 AccessPolicy 的服务 | 第31章 |
| ChunkingStrategyResolver | 根据文档类型自动匹配 chunk 参数 | 第32章 |
| bias_mode | 检索偏向开关：balanced / semantic_bias / keyword_bias | 第34章 |

---
"""

with open(FILE, "r", encoding="utf-8") as f:
    content = f.read()

# Insert after the opening quote block (after line 5)
# Find the first "---" after the title
first_sep = content.find("---\n")
if first_sep != -1:
    content = content[:first_sep + 4] + glossary + content[first_sep + 4:]

# Insert at the very end (before the final closing line)
final_line = "> 本文档完。如有疑问，参考官方文档：https://milvus.io/docs"
final_idx = content.rfind(final_line)
if final_idx != -1:
    content = content[:final_idx] + glossary + "\n" + content[final_idx:]

with open(FILE, "w", encoding="utf-8") as f:
    f.write(content)

print("Glossary inserted at beginning and end.")
