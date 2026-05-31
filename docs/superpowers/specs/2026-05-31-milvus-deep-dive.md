# Milvus 深度指南：从入门到生产

> 本文档面向：正在使用或准备使用 Milvus 的开发者、架构师、运维工程师。
> 要求：看完能给别人讲清楚 Milvus 是什么、怎么用、坑在哪、什么时候选它。

---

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

## 第0章：系统视角——Milvus 知识体系全景图

### 0.1 为什么需要一张全景图

前面 30 章把 Milvus 的知识点拆成了碎片——每章一个主题，适合逐章学习。但生产环境中遇到的问题往往不是单一知识点能解决的，而是**多个组件、多个决策、多个参数交织在一起**。这一章用三张图把 30 章碎片串成一个整体：

1. **数据流图**：一条文档从原始文件到最终答案的完整链路
2. **组件协作图**：Milvus 内部各层怎么配合，和外部系统怎么交互
3. **决策树**：遇到具体场景时，按什么逻辑选索引、选参数、选策略

### 0.2 数据流全景图

```
┌─────────────┐    ┌─────────────┐    ┌─────────────┐    ┌─────────────┐
│  原始文档    │ → │  解析切分    │ → │  Embedding  │ → │  Milvus 索引 │
│  (PDF/Word)  │    │  (512/1024)  │    │  (768/1024维)│    │  (HNSW/IVF)  │
└─────────────┘    └─────────────┘    └─────────────┘    └─────────────┘
                                                              ↑
┌─────────────┐    ┌─────────────┐    ┌─────────────┐    │
│  LLM 生成    │ ← │  Rerank 精排 │ ← │  RRF 融合    │ ← │  ANN 搜索    │
│  最终答案    │    │  (Top-K)     │    │  (dense+sparse)│    │  (COSINE)    │
└─────────────┘    └─────────────┘    └─────────────┘    └─────────────┘
                                                              ↑
                                                        ┌─────────────┐
                                                        │  用户查询    │
                                                        │  + ACL 过滤  │
                                                        └─────────────┘
```

**这张图里的每个环节，对应文档的哪些章节？**

| 环节 | 对应章节 | 核心决策点 |
|---|---|---|
| 解析切分 | 第14章（Schema）、第15章（DataType）、本项目 Chunking 策略 | chunk_size 选 512 还是 1024？重叠率多少？ |
| Embedding | 第20章（Metric Type） | 选 COSINE 还是 L2？维度固定后不可改 |
| Milvus 索引 | 第16-19章（索引类型） | HNSW（快但内存大）vs IVF_PQ（省内存但召回低） |
| ANN 搜索 | 第21章（搜索参数） | ef=64 够吗？limit 设多少？ |
| ACL 过滤 | 第22章（标量过滤）、第24章（RBAC） | 过滤条件在服务端做还是客户端做？ |
| RRF 融合 | 本项目代码（_rrf_merge） | rank_constant=60 的含义 |
| Rerank 精排 | 本项目代码（RerankService） | 什么时候需要 rerank？ |

### 0.3 组件协作图（本项目视角）

```
┌─────────────────────────────────────────────────────────────────────────┐
│                         企业 RAG 检索链路                                 │
├─────────────────────────────────────────────────────────────────────────┤
│  上游写入                                                                │
│  KnowledgeIngestionService._index_documents ──→ KnowledgeVectorStore    │
│       (解析切分后的 Document 列表)              (index_documents)        │
│                                              ├─→ _persist_local_index   │
│                                              └─→ _try_build_milvus_index │
│                                                                         │
│  上游权限                                                                │
│  AccessPolicyResolver ──→ AccessPolicy ──→ _build_milvus_filter         │
│       (用户角色/部门/项目)                    (expr 字符串)               │
│                                                                         │
│  检索主入口                                                              │
│  KnowledgeVectorStore.search()                                          │
│    ├── dense 主路径：Milvus.max_marginal_relevance_search(expr=...)     │
│    ├── sparse 补充路径：_sparse_search(keywords=...)                    │
│    ├── 本地回退路径：_lexical_search()（Milvus 不可用时）                │
│    ├── RRF 融合：_rrf_merge(dense, sparse)                              │
│    └── rerank 精排：RerankService.rerank()                              │
│                                                                         │
│  下游消费                                                                │
│  retrieval_pipeline ──→ citation_builder ──→ LLM 生成回答               │
└─────────────────────────────────────────────────────────────────────────┘
```

**关键设计约束（安全红线）：**
- dense 路径、sparse 路径、本地回退路径**必须复用同一套 ACL 逻辑**
- Milvus 异常时回退到本地检索，如果本地过滤和 Milvus expr 不一致，就会形成权限漏洞
- 这是本项目 `KnowledgeVectorStore` 设计中的第一条安全原则

### 0.4 决策树：遇到场景怎么选

**场景一：刚上线，数据量 10 万条以内**
```
→ 用 HNSW + COSINE（默认配置）
→ chunk_size=512, overlap=128
→ 不需要调参，默认即最优
```

**场景二：数据量涨到 500 万，内存吃紧**
```
→ 评估是否切换到 IVF_SQ8（内存降 70%，召回率降 2-3%）
→ 或增加 QueryNode 机器
→ 不要同时改索引类型和调参数，一次只改一个变量
```

**场景三：用户反馈搜不到某个关键词**
```
→ 检查该词是否在 sparse 路径的 keywords 中
→ 检查 bias_mode 是否被设为 semantic_bias（会压缩 sparse 候选数）
→ 检查 ACL 过滤是否误排除了目标文档
```

**场景四：Milvus 连接超时，服务降级**
```
→ 检查 _try_build_milvus_index 中的异常捕获
→ 检查 Milvus 是否运行：docker ps | grep milvus
→ 检查 config 中的 host/port 是否正确
→ 本地回退路径是否正常（_lexical_search 是否返回结果）
```

### 0.5 30 章地图索引

| 如果你想知道... | 读哪几章 |
|---|---|
| Milvus 是什么、为什么存在 | 第2-3章 |
| 和 pgvector/Qdrant/Pinecone 怎么选 | 第4章 |
| Milvus 内部怎么工作的（架构） | 第5-9章 |
| 数据怎么写进去、怎么搜出来 | 第10-11章 |
| 怎么用 Python 连上 Milvus | 第12-13章 |
| 怎么设计 Schema | 第14-15章 |
| 索引怎么选、参数怎么调 | 第16-21章 |
| 过滤、混合搜索、一致性 | 第22-24章 |
| 可视化工具怎么用 | 第25章 |
| 生产环境踩过什么坑 | 第26-28章 |
| 2026 年趋势和选型 | 第29章 |
| 本项目怎么用的 Milvus | 第31-34章（新增） |
| 全部浓缩成一张表 | 第30章 |

---

## 第1章：封面与导读

### 1.1 本文档讲什么

本文档是一份 Milvus（米维思）向量数据库的深度技术指南，共 34 章，覆盖以下主题：

| 章节 | 内容 | 难度 | 是否含重难点 |
|---|---|---|---|
| 0 | 系统视角——知识体系全景图 | 导读 | — |
| 1 | 封面与导读、术语速查 | 导读 | — |
| 2-3 | Milvus 是什么、为什么需要向量数据库 | 入门 | — |
| 4-5 | 技术选型与整体架构 | 入门 | — |
| 6-9 | 四大核心组件逐层拆解 | 进阶 | — |
| 10-11 | 数据写入与查询的完整链路 | 进阶 | — |
| 12-15 | Python SDK（pymilvus）连接与 Schema | 实操 | — |
| 16-20 | 索引类型、Metric Types、搜索参数 | 核心 | **第16-18章** |
| 21-24 | 过滤、一致性、权限控制 | 进阶 | **第22-24章** |
| 25 | Attu 可视化工具 | 实操 | — |
| 26-28 | 生产踩坑实录 | 必读 | **第26-28章** |
| 29-30 | 2026 选型建议与测试题 | 总结 | — |
| 31-32 | 本项目实战：架构、索引、Chunking | 实战 | — |
| 33-34 | 重难点：ACL 一致性与 RRF 融合 | 重难点 | **第33-34章** |

### 1.2 重难点章节速查

以下章节建议精读，其余章节可按需查阅：

| 优先级 | 章节 | 重难点内容 | 为什么重要 |
|---|---|---|---|
| P0 | 第16-18章 | HNSW vs IVF 系列索引的选型与参数调优 | 索引类型直接决定查询速度、召回率和内存成本，选错后重建代价极高 |
| P0 | 第20章 | Metric Type（COSINE/L2/IP）的选择 | 一旦创建 Collection 后不可更改，选错只能删库重建 |
| P0 | 第33章 | ACL 过滤在三套链路中的一致性 | 安全红线：Milvus 宕机后回退到本地检索时，权限过滤不能失效 |
| P1 | 第22章 | 标量过滤与混合搜索 | 生产查询几乎都带 metadata filter，过滤性能直接影响用户体验 |
| P1 | 第23章 | Consistency Level 的权衡 | 强一致性延迟高，最终一致性可能读到旧数据，需按业务场景选型 |
| P1 | 第34章 | RRF 融合与 Rerank 调优 | 多路检索的融合策略决定最终召回质量，调参需要系统化方法 |
| P2 | 第26-28章 | 连接超时、Schema 维度不匹配、版本兼容 | 生产踩坑实录，提前了解可避免上线后半夜救火 |
| P2 | 第27章 | Dimension mismatch | 换 Embedding Model 时最常见的错误，需要预先设计兼容策略 |

### 1.2 官方文档速查

- 官方架构文档：https://milvus.io/docs/architecture_overview.md
- pymilvus API 文档：https://milvus.io/docs/python_sdk.md
- 版本发布说明：https://milvus.io/docs/release_notes.md
- GitHub Issues：https://github.com/milvus-io/milvus/issues

### 1.3 关键术语中英文对照

| 中文 | 英文全称 | 缩写 |
|---|---|---|
| 向量数据库 | Vector Database | Vector DB |
| 近似最近邻搜索 | Approximate Nearest Neighbor Search | ANN Search |
| 图索引 | Hierarchical Navigable Small World | HNSW |
| 倒排文件索引 | Inverted File Index | IVF |
| 乘积量化 | Product Quantization | PQ |
| 标量量化 | Scalar Quantization | SQ |
| 余弦相似度 | Cosine Similarity | COSINE |
| 欧氏距离 | Euclidean Distance / L2 Distance | L2 |
| 内积 | Inner Product | IP |
| 访问层 | Access Layer | — |
| 协调层 | Coordinator Service | — |
| 流式节点 | Streaming Node | — |
| 查询节点 | Query Node | — |
| 数据节点 | Data Node | — |
| 元数据存储 | Meta Storage | — |
| 对象存储 | Object Storage | — |
| 写前日志 | Write-Ahead Log | WAL |
| 强一致性 | Strong Consistency | — |
| 最终一致性 | Eventual Consistency | — |

---

## 第2章：什么是 Milvus（小白理解）

### 2.1 一句话解释

Milvus 是一个**专为 AI 应用设计的开源分布式向量数据库**，用来高效存储和搜索高维向量。

### 2.2 为什么叫"向量数据库"

传统数据库（如 MySQL、PostgreSQL）存的是**结构化数据**——每行每列都是数字、字符串、日期。你可以用 SQL 查询：

```sql
SELECT * FROM users WHERE age > 25 AND city = 'Beijing';
```

但 AI 时代，你需要存的是**向量**（Vector）——一段文本、一张图片、一段语音，经过 Embedding Model（嵌入模型）处理后，变成几百到几千维的浮点数数组。

比如这句话："今天天气很好"，经过 Embedding Model 处理后，变成这样：

```python
[0.023, -0.156, 0.789, ..., 0.412]  # 共 768 个或 1024 个或 3072 个浮点数
```

向量数据库的核心能力：**给你一段文本，快速找到语义最相似的 N 段文本**。

### 2.3 小白理解：向量搜索 = 语义找朋友

想象一个图书馆。传统数据库是按书名、作者、ISBN 找书——你必须知道准确信息。

向量数据库是**按"意思"找书**：
- 你说："我想找讲人工智能发展史的书"
- 数据库把这句话转成向量
- 在几千万本书的向量里，找"意思最接近"的 N 本
- 返回：《人工智能简史》《深度学习》《AI 新生》...

这个过程叫**语义搜索（Semantic Search）**，是 RAG（Retrieval-Augmented Generation，检索增强生成）的核心组件。

### 2.4 Milvus 在 RAG 中的位置

```
用户提问 → Embedding Model → 向量 → Milvus 搜索 → 召回 Top-K 文本块 → LLM 生成回答
```

Milvus 负责中间"向量 → 召回 Top-K"这一步。它的快慢、准不准，直接决定 RAG 回答的质量。

### 本章测试题

**题目 1**：向量数据库和传统数据库（如 MySQL）的核心区别是什么？

**答案**：传统数据库存储结构化数据（数字、字符串），用精确条件查询；向量数据库存储高维浮点数组（向量），用相似度度量做近似最近邻搜索（ANN Search）。传统数据库查"等于"，向量数据库查"像什么"。

**题目 2**：在 RAG 系统中，Milvus 通常位于哪个环节？

**答案**：用户提问经过 Embedding Model 变成查询向量后，Milvus 负责在该向量上执行 ANN 搜索，召回语义最相似的 Top-K 文本块，然后把这些块交给 LLM 生成最终回答。Milvus 是 RAG 检索层的核心组件。

---

## 第3章：向量数据库为什么存在

### 3.1 没有向量数据库之前，人们怎么做的

**方案一：暴力计算（Brute Force）**

把每段文本的向量都存在内存里，查询时逐个计算距离，排序取最小。

- 1000 条数据：可以接受，毫秒级
- 100 万条数据：需要几十秒到几分钟
- 10 亿条数据：不可能

**方案二：近似算法库（FAISS、Annoy、ScaNN）**

Facebook 的 FAISS、Google 的 ScaNN 提供了高效的 ANN 算法，但它们是**算法库**，不是数据库：
- 没有持久化（重启数据消失）
- 没有分布式（单机上限就是硬件上限）
- 没有 CRUD（不能增删改查）
- 没有权限控制、没有监控、没有备份

### 3.2 向量数据库解决了什么问题

| 问题 | 传统算法库 | 向量数据库（Milvus） |
|---|---|---|
| 数据持久化 | 无 | 有（etcd + 对象存储） |
| 分布式扩展 | 单机 | 水平扩展 |
| 增删改查 | 只能批量导入 | 完整的 CRUD |
| 标量过滤 | 自己实现 | 原生支持 |
| 多租户隔离 | 自己实现 | RBAC + Partition |
| 监控告警 | 自己搭 | Prometheus + Grafana |
| 运维工具 | 无 | Attu 可视化 |

### 3.3 什么时候必须用向量数据库

- 数据量超过 100 万条向量
- 需要实时增删改（不是只读）
- 需要多字段过滤（如"只搜 2024 年的合同"）
- 需要高可用、分布式部署
- 需要权限隔离（不同部门看不同数据）

### 3.4 什么时候可以用轻量方案

- 数据量 < 10 万条，且只读 → FAISS 文件即可
- 已经有 PostgreSQL → 先用 pgvector 插件试试
- 原型验证阶段 → Chroma、Qdrant 单机版

### 本章测试题

**题目 3**：FAISS 和 Milvus 的本质区别是什么？什么时候选 FAISS，什么时候选 Milvus？

**答案**：FAISS 是算法库，提供高效的 ANN 搜索算法，但没有持久化、分布式、CRUD、权限控制等企业级功能；Milvus 是完整的数据库系统，具备持久化、水平扩展、标量过滤、RBAC、监控等。数据量 < 10 万且只读时选 FAISS；需要实时写入、多租户、分布式、权限控制时选 Milvus。

---

## 第4章：Milvus vs 其他向量数据库——2026 选型指南

### 4.1 五大向量数据库对比总览

| 数据库 | 类型 | 最佳场景 | 核心优势 | 核心劣势 | 价格模型 |
|---|---|---|---|---|---|
| **Milvus** | 开源分布式 | 亿级规模、Kubernetes 环境 | 分布式架构、分层存储、GPU 索引 | 运维复杂（需 etcd、MinIO） | 免费（自托管） |
| **pgvector** | PostgreSQL 插件 | 已有 Postgres、<1000万向量 | 零新基建、统一 SQL | 大向量规模性能受限 | 免费 |
| **Qdrant** | 开源（Rust）+ 托管 | 高性能过滤、欧盟合规 | 最快 p99 延迟、最佳过滤 | 生态相对小 | 免费 / $25+/月 |
| **Pinecone** | 全托管 | 零运维团队 | 最简单的开发体验 | 贵、vendor lock-in | $70+/月起 |
| **Weaviate** | 开源 + 托管 | 混合搜索、知识图谱 | 原生混合搜索、GraphQL | 内存占用大、学习曲线陡 | 免费 / $25+/月 |

### 4.2 按规模选型（2026 年共识）

**< 100 万向量**
默认 pgvector（如果你有 PostgreSQL）或 Chroma（纯原型）。性能差异在这个规模无关紧要。

**100 万 - 1000 万向量**
pgvector 仍可用，但 HNSW 索引可能占用 60-70GB 内存。如果需要复杂元数据过滤或高并发，考虑 Qdrant 或 Weaviate。

**1000 万 - 1 亿向量**
专用向量数据库的甜点区间。Qdrant 以低延迟领先（p99 ~12ms），Weaviate 在混合搜索场景最强，Milvus 开始展现分布式优势。

**1 亿 - 10 亿+ 向量**
Milvus 是开源方案的标准答案。分层存储（热数据 RAM、温数据 NVMe、冷数据 S3）+ GPU 索引，使其在超大规模场景无可替代。

### 4.3 关键决策因素

**混合搜索需求（向量 + 关键词）**
1. Weaviate（原生最成熟）
2. Qdrant（2024 年后很强）
3. Milvus（需额外配置 sparse vector）

**合规与数据驻留**
- 欧洲 GDPR/AI Act → Qdrant 或 Weaviate 自托管
- 美国 → Pinecone 最简单
- 中国 → Milvus（开源可控）或 Zilliz Cloud（Milvus 的托管服务）

**运维能力**
- 无运维团队 → Pinecone（贵但省心）
- 有 K8s 团队 → Milvus（发挥最大价值）
- 有小团队能运维 → Qdrant（单二进制，相对简单）

### 4.4 性能基准速查（2026 年数据）

**Cohere1M 数据集，Milvus 工程基准测试：**

| Index 类型 | QPS | p99 延迟 | 召回率 | 内存 |
|---|---|---|---|---|
| HNSW | 1,885 | 5.4 ms | ~94.4% | 3.24 GB |
| IVF_FLAT | 266 | 17.3 ms | ~95.4% | 3.0 GB |
| IVF_PQ | 208 | 29.2 ms | ~92.8% | **0.375 GB** |

来源：Milvus Blog, "A Brief Introduction to the ScaNN Index"（2026 年 1 月）

### 本章测试题

**题目 4**：如果你的团队已有 PostgreSQL，向量数据约 500 万条，需要简单的语义搜索，2026 年的默认推荐是什么？为什么？

**答案**：默认推荐 pgvector。原因是 500 万向量在 pgvector 的处理范围内，且团队已有 PostgreSQL 运维经验，不需要引入新的基础设施。只有在实测发现 pgvector 的延迟或召回率不满足需求时，才考虑迁移到专用向量数据库。

**题目 5**：Milvus 在"1 亿 - 10 亿+ 向量"场景的核心优势是什么？

**答案**：Milvus 采用存算分离的分布式架构，支持分层存储（热数据放 RAM、温数据放 NVMe、冷数据放 S3），原生支持 GPU 索引加速，是开源方案中唯一能在十亿级向量规模下保持可扩展性和可控运维成本的向量数据库。

---

## 第5章：Milvus 架构概览——四大独立层

### 5.1 整体设计哲学

Milvus 采用**存算分离（Storage-Compute Disaggregation）** + **数据平面/控制平面分离**的架构。

通俗理解：
- **存算分离**：数据存在对象存储（S3/MinIO）里，计算节点（Query Node）是无状态的，可以随便扩缩容，重启不丢数据
- **控制/数据分离**：管元数据的（Coordinator）和实际查数据的（Worker）分开，互不影响

### 5.2 四层架构图

```
┌─────────────────────────────────────────────────────────────┐
│                      Access Layer（访问层）                    │
│              无状态 Proxy，接收客户端请求                      │
├─────────────────────────────────────────────────────────────┤
│                     Coordinator（协调层）                     │
│              集群大脑：调度任务、管理元数据、维护一致性           │
├─────────────────────────────────────────────────────────────┤
│                    Worker Nodes（工作节点）                    │
│    Streaming Node │ Query Node │ Data Node                   │
│    处理实时写入      │ 处理历史查询  │ 离线 compaction/建索引     │
├─────────────────────────────────────────────────────────────┤
│                      Storage（存储层）                         │
│    etcd（元数据） │ WAL（写前日志） │ Object Storage（数据文件）   │
└─────────────────────────────────────────────────────────────┘
```

### 5.3 为什么设计成四层

**水平扩展**：每层都可以独立扩缩容。查询量大？加 Query Node。写入量大？加 Streaming Node。

**故障隔离**：Proxy 挂了不影响数据。Query Node 挂了，Coordinator 会把它的数据调度给其他节点。

**云原生**：每层都是无状态（除了 Coordinator 是单点，但有 HA 机制），天然适合 Kubernetes。

### 5.4 官方架构文档

来源：https://milvus.io/docs/architecture_overview.md

### 本章测试题

**题目 6**：Milvus 的"存算分离"架构具体指什么？这种设计带来了什么好处？

**答案**：存算分离指数据持久化存储在 Object Storage（S3/MinIO）中，而计算节点（Query Node、Streaming Node 等）是无状态的，不保存业务数据。好处包括：计算节点可以独立扩缩容；节点故障不会丢数据；重启后从对象存储重新加载数据即可恢复；天然支持云原生环境下的弹性伸缩。

---

## 第6章：Access Layer（访问层）详解

### 6.1 职责

Access Layer 由一组**无状态代理（Stateless Proxies）**组成，是用户请求的入口。

**做的事情：**
1. 接收客户端请求（insert、search、query）
2. 验证请求合法性（鉴权、参数校验）
3. 把请求路由到正确的下游节点
4. 聚合下游返回的中间结果，做最终 reduce
5. 把结果返回给客户端

### 6.2 为什么叫"无状态"

Proxy 不保存任何业务数据，也不保存会话状态。你可以：
- 前面挂 Nginx / K8s Ingress 做负载均衡
- 随时增加或减少 Proxy 数量
- 一个 Proxy 挂了，客户端切到另一个即可

### 6.3 MPP（大规模并行处理）

当执行搜索时，Proxy 会把请求发给多个 Query Node / Streaming Node，收集所有结果后：
1. 合并结果
2. 去重
3. 排序
4. 截断到 limit 指定的数量
5. 返回

这个过程叫**结果归约（Result Reduce）**。

### 6.4 小白理解

Access Layer 就像**餐厅前台**：
- 接待客人（接收请求）
- 检查预订（验证请求）
- 把客人安排到不同服务员（路由）
- 汇总各桌的订单（聚合结果）
- 告诉厨房总共要做什么（下发任务）

前台本身不做饭、不端菜，但没有前台餐厅会乱套。

### 本章测试题

**题目 7**：Access Layer 的 Proxy 为什么设计为"无状态"？这对负载均衡和故障恢复有什么意义？

**答案**：Proxy 无状态意味着它不保存业务数据或会话信息，所有请求都可以由任意 Proxy 处理。这样可以在 Proxy 前挂 Nginx 或 K8s Ingress 做负载均衡，任意增加或减少 Proxy 实例。单个 Proxy 故障时，客户端流量自动切换到其他 Proxy，无需状态迁移，实现秒级故障恢复。

---

## 第7章：Coordinator（协调层）详解

### 7.1 职责

Coordinator 是整个集群的**大脑**，任何时刻只有一个活跃实例（有 Standby 做高可用）。

**做的事情：**

| 职责 | 说明 |
|---|---|
| DDL / DCL 管理 | 创建/删除 Collection、Partition、Index |
| TSO 管理 | Timestamp Oracle，给每个操作分配全局唯一时间戳 |
| 流式服务管理 | 绑定 WAL 与 Streaming Node，提供服务发现 |
| 查询管理 | 管理 Query Node 拓扑、负载均衡、查询视图 |
| 历史数据管理 | 分发离线任务（compaction、索引构建）给 Data Node |

### 7.2 TSO（Timestamp Oracle）

TSO 是 Milvus 的**时间戳服务器**，给每个写操作分配一个单调递增的时间戳。

为什么需要？
- 分布式环境下，不同机器的时间可能不同步
- TSO 保证所有节点看到的操作顺序是一致的
- 这是实现不同 Consistency Level 的基础

### 7.3 高可用机制

虽然 Coordinator 是单点，但 Milvus 通过 etcd 实现了 HA：
- 一个 Active Coordinator 在处理请求
- 一个或多个 Standby Coordinator 在监听
- Active 挂了，Standby 通过 etcd 选举成为新的 Active
- 切换时间通常在秒级

### 7.4 小白理解

Coordinator 就像**餐厅经理**：
- 决定今天哪些菜可以点（DDL）
- 记录每单的时间顺序（TSO）
- 给服务员分配负责的桌子（调度）
- 检查哪些桌子需要收拾（compaction）
- 安排人建新的菜单索引（索引构建）

经理不直接服务客人，但没有经理，服务员不知道谁该干什么。

### 本章测试题

**题目 8**：Coordinator 的 TSO（Timestamp Oracle）在分布式环境中起什么作用？

**答案**：TSO 给每个写操作分配一个全局单调递增的时间戳。由于分布式系统中各机器的本地时钟可能不同步，TSO 保证了所有节点对操作顺序有一致的认知，这是实现不同 Consistency Level（强一致性、有界旧值等）的基础。

---

## 第8章：Worker Nodes（工作节点）详解

### 8.1 三种 Worker Node

Worker Nodes 是**执行指令的"手脚"**，它们是无状态的，因为存储/计算已经分离。

| Worker Node | 角色 | 处理的数据 |
|---|---|---|
| **Streaming Node** | 流式节点 | 实时写入的 growing data（增长中数据） |
| **Query Node** | 查询节点 | 历史 sealed data（密封数据） |
| **Data Node** | 数据节点 | 离线 compaction、索引构建 |

### 8.2 Streaming Node

Streaming Node 是**分片级的小脑**：
- 提供分片级别的一致性
- 通过 WAL 实现故障恢复
- 处理 growing data 的查询（刚写入但还没密封的数据）
- 把 growing data 转换成 sealed data（密封数据）

**Growing data vs Sealed data：**
- Growing data：刚 insert 进去，还在内存里，可以被搜到
- Sealed data：达到一定大小或时间后，被压缩成 segment，存到对象存储

### 8.3 Query Node

Query Node 是**查询的主力**：
- 从对象存储加载 sealed data
- 加载索引文件到内存
- 执行向量搜索
- 返回中间结果给 Proxy

Query Node 的数量直接决定查询吞吐量。Query Node 越多，能同时处理的查询越多。

### 8.4 Data Node

Data Node 是**后台勤杂工**：
- Compaction：把小 segment 合并成大 segment，减少查询时的随机 IO
- 索引构建：为 sealed data 构建 ANN 索引（HNSW、IVF 等）
- 数据清理：删除过期数据

Data Node 不参与实时查询，只在后台干活。

### 8.5 小白理解

Worker Nodes 就像**餐厅后厨团队**：
- Streaming Node = **备菜台**：处理刚到的订单，先把菜备好
- Query Node = **炒菜师傅**：真正做菜（搜索），手艺好坏直接影响上菜速度
- Data Node = **清洁/备料组**：闲时整理冰箱、切好明天的食材（compaction、建索引）

### 本章测试题

**题目 9**：Streaming Node 和 Query Node 分别处理什么数据？为什么搜索时要同时查这两个节点？

**答案**：Streaming Node 处理 Growing data（刚写入、在内存中、尚未密封的数据），Query Node 处理 Sealed data（已 Flush、在对象存储中、已建索引的数据）。搜索时同时查两者是因为 Milvus 要保证"写入立即可搜"的语义——刚写入但尚未密封的数据必须能被搜到，所以两个来源的结果都要合并。

---

## 第9章：Storage（存储层）详解

### 9.1 三个子系统

| 组件 | 技术 | 存什么 |
|---|---|---|
| **Meta Storage** | etcd | Collection schema、checkpoint、节点注册信息 |
| **Log Broker / WAL** | Kafka / Pulsar / Woodpecker | 每条写入操作的日志 |
| **Object Storage** | S3 / MinIO / Azure Blob | 日志快照、索引文件、查询结果 |

### 9.2 Meta Storage（etcd）

etcd 是一个高可用的分布式键值存储。在 Milvus 中，etcd 存：
- Collection 的 Schema（字段定义、索引定义）
- 各节点的注册信息和健康状态
- 分布式事务的锁信息
- Checkpoint（数据恢复点）

**为什么选 etcd？**
- 高可用：天然支持 Raft 共识算法
- 强一致性：读写都是强一致的
- 事务支持：支持多 key 的原子操作

**运维要点：**
- etcd 磁盘不能满，否则 Milvus 会卡死
- etcd 的 fsync 延迟直接影响 Milvus 响应速度
- 建议给 etcd 专用 SSD

### 9.3 Log Broker / WAL（写前日志）

WAL 记录每一条写入操作。如果节点挂了，可以通过重放 WAL 恢复数据。

**三种实现：**

| 实现 | 特点 | 适用场景 |
|---|---|---|
| **Pulsar** | Apache 项目，功能丰富 | 大规模生产环境 |
| **Kafka** | 生态成熟，吞吐高 | 已有 Kafka 基础设施 |
| **Woodpecker** | Milvus 自研，零磁盘 WAL（v2.6 引入） | 简化运维，直接写对象存储 |

Woodpecker 是 Milvus 2.6+ 的新特性，把 WAL 直接写到对象存储，不需要额外维护 Pulsar/Kafka 集群。

### 9.4 Object Storage（对象存储）

对象存储存真正的数据文件：
- **Log snapshots**：WAL 的定期快照
- **Index files**：ANN 索引文件（HNSW 图、IVF 聚类中心等）
- **Query results**：某些查询的中间结果
- **Raw data**：密封后的原始向量数据

**为什么用对象存储？**
- 低成本：S3 每 GB 每月几分钱
- 高可用：对象存储天然多副本
- 无限扩展：不需要担心磁盘满了

### 9.5 小白理解

Storage 层就像**餐厅的仓库系统**：
- etcd = **总账本**：记录菜单、员工名单、今日营业状态（元数据）
- WAL = **点餐流水单**：每一笔订单都先记在小票上，丢了可以重打
- Object Storage = **大冰柜**：所有食材、半成品、调料都存这里，便宜量大

### 本章测试题

**题目 10**：Milvus 2.6 引入的 Woodpecker 相比 Pulsar/Kafka 有什么优势？

**答案**：Woodpecker 是 Milvus 自研的零磁盘 WAL（Write-Ahead Log）实现，它直接把日志写到对象存储中。相比 Pulsar/Kafka，Woodpecker 不需要额外维护一个消息队列集群，大幅降低了运维复杂度，同时仍然保证写入的持久性和故障恢复能力。

---

## 第10章：数据流——Insert（写入路径）

### 10.1 完整写入流程

```
Client → Proxy → Streaming Node → WAL → Growing Segment → Flush → Sealed Segment → Object Storage
                                                          ↓
                                                    Data Node → Build Index → Object Storage
```

### 10.2 步骤拆解

**Step 1：Client 发送 insert 请求**

```python
client.insert(collection_name="docs", data=[{"vector": [...], "text": "..."}])
```

**Step 2：Proxy 接收并验证**
- 检查 Collection 是否存在
- 检查字段类型是否匹配
- 分配时间戳（向 Coordinator 申请 TSO）

**Step 3：路由到 Streaming Node**
- Proxy 根据主键哈希，决定数据去哪个 Streaming Node（分片）

**Step 4：写入 WAL**
- Streaming Node 先把操作写到 WAL（Pulsar/Kafka/Woodpecker）
- 这是"写前日志"，保证数据不会丢

**Step 5：写入 Growing Segment**
- 数据进入内存中的 Growing Segment
- 此时数据已经可以**被搜索到**（但性能不如密封后的数据）

**Step 6：Flush → Sealed Segment**
- Growing Segment 达到阈值（大小或时间），被 Flush
- 数据被压缩成 Sealed Segment，存到 Object Storage

**Step 7：Data Node 后台建索引**
- Data Node 从 Object Storage 读取 Sealed Segment
- 构建 ANN 索引（HNSW、IVF 等）
- 索引文件写回 Object Storage

### 10.3 关键概念

**Segment（段）**：Milvus 存储数据的基本单位。一个 Collection 包含多个 Segment，每个 Segment 是一批数据的集合。

**Growing Segment**：还在增长的段，数据在内存中，没建索引。

**Sealed Segment**：已经密封的段，数据在对象存储中，有索引，查询更快。

**Flush**：手动或自动把 Growing Segment 变成 Sealed Segment 的操作。

### 10.4 小白理解

Insert 就像**餐厅点单流程**：
1. 客人下单（Client insert）
2. 前台确认菜单有效（Proxy 验证）
3. 小票机打单（写入 WAL）
4. 备菜台开始准备（Growing Segment）
5. 到一定数量后，整单送进厨房（Flush）
6. 清洁组整理厨房、切好备料（Data Node 建索引）

### 本章测试题

**题目 11**：Growing Segment 和 Sealed Segment 的主要区别是什么？Data Node 在写入流程中起什么作用？

**答案**：Growing Segment 是刚写入、仍在内存中、尚未密封的数据段，可以被搜索但无索引；Sealed Segment 是达到阈值后 Flush 到 Object Storage 的数据段，已建 ANN 索引，查询性能更好。Data Node 在后台负责离线任务：把小 Segment 合并成大 Segment（compaction）以减少查询时的随机 IO，并为 Sealed Segment 构建 ANN 索引。

---

## 第11章：数据流——Search（搜索路径）

### 11.1 完整搜索流程

```
Client → Proxy → [Streaming Node + Query Node] → Result Reduce → Client
```

### 11.2 步骤拆解

**Step 1：Client 发送 search 请求**

```python
client.search(
    collection_name="docs",
    data=[[0.1, 0.2, ...]],  # 查询向量
    limit=10,
    output_fields=["text"]
)
```

**Step 2：Proxy 接收请求**
- 验证 Collection 已加载（loaded）
- 解析搜索参数

**Step 3：并行发送给所有相关节点**
- 查询向量被发给所有 Streaming Node（搜 growing data）
- 查询向量被发给所有 Query Node（搜 sealed data）

**Step 4：各节点执行本地搜索**
- Streaming Node：在内存中的 growing data 上暴力搜索（数据量少，暴力即可）
- Query Node：加载索引到内存，执行 ANN 搜索

**Step 5：多级结果归约**
- Query Node 返回本节点的 Top-K
- Streaming Node 返回本节点的 Top-K
- Proxy 合并所有结果，重新排序，取全局 Top-K

**Step 6：返回给 Client**

### 11.3 为什么搜两个地方

因为数据可能同时存在于：
- **Growing Segment**（刚写入，在 Streaming Node 内存中）
- **Sealed Segment**（已密封，在 Query Node 加载的索引中）

Milvus 要保证**写入立即可搜**，所以两个地方都要查。

### 11.4 加载 Collection（Load）

搜索前必须执行 `load_collection()`：

```python
client.load_collection("docs")
```

这会把 Sealed Segment 的索引文件从 Object Storage 加载到 Query Node 的内存中。

**如果不 load：**
- 报错：`collection not loaded`
- 或者搜索极慢（Milvus 会尝试实时加载）

### 11.5 小白理解

Search 就像**客人问"有没有宫保鸡丁"**：
1. 客人问前台（Client → Proxy）
2. 前台问所有厨师（Proxy 广播给所有 Worker）
3. 每个厨师看看自己负责的区域的食材（本地搜索）
4. 每个厨师报出自己找到的最像的几道菜（返回 Top-K）
5. 前台汇总所有厨师的推荐，选出全局最像的 N 道（Result Reduce）
6. 告诉客人（返回结果）

### 本章测试题

**题目 12**：为什么搜索前必须先执行 `load_collection()`？如果不执行会怎样？

**答案**：`load_collection()` 把 Sealed Segment 的索引文件从 Object Storage 加载到 Query Node 的内存中。如果不执行，Milvus 会报 `collection not loaded` 错误，或者在某些版本下尝试实时加载导致搜索极慢。只有加载到内存后，ANN 索引才能被高效使用。

---

## 第12章：pymilvus 连接方式——MilvusClient 现代 API

### 12.1 两种 API 风格

pymilvus 提供两种 API：

| API 风格 | 状态 | 特点 |
|---|---|---|
| **ORM 风格**（旧版） | 已废弃（deprecated） | `connections.connect()` + `Collection()` + `utility` |
| **MilvusClient**（新版） | 推荐（v2.4+） | 统一的 client 对象，所有操作通过方法调用 |

2026 年，**MilvusClient 是唯一推荐的方式**。

### 12.2 基本连接

```python
from pymilvus import MilvusClient

# 本地 Milvus
client = MilvusClient(uri="http://localhost:19530")

# Milvus Lite（嵌入式，无需服务器）
client = MilvusClient("milvus_demo.db")

# 认证连接 / Zilliz Cloud
client = MilvusClient(
    uri="https://in01-xxx.vectordb.zillizcloud.com:19538",
    token="user:password"
)

# 验证连接
print(client.get_server_version())  # 例如 "v2.6.11"
print(client.list_collections())
```

### 12.3 连接参数

| 参数 | 说明 |
|---|---|
| `uri` | 完整地址：`http://host:port` 或本地 `.db` 路径 |
| `token` | 认证字符串：`username:password` 或 API Key |
| `db_name` | 目标数据库名（可选，默认 `default`） |
| `timeout` | 超时时间（秒），生产环境建议 ≥30 |

### 12.4 超时设置（生产必调）

```python
# 默认 10 秒在负载高时不够
client = MilvusClient(
    uri="http://localhost:19530",
    timeout=60  # 建议 30-60 秒
)
```

**为什么重要？**
- 大数据量插入、Load Collection、建索引都可能超过 10 秒
- 跨可用区部署时网络延迟更高
- 2026 年生产环境的推荐值是 30-60 秒

### 12.5 小白理解

MilvusClient 就像**餐厅的电话订餐系统**：
- 你需要先拨号（`uri`）
- 如果有会员验证，报会员卡号（`token`）
- 电话线不能响一声就挂（`timeout`）
- 拨通后你可以点餐、查询、取消（调用各种方法）

### 本章测试题

**题目 13**：2026 年 pymilvus 推荐的连接方式是什么？生产环境的 timeout 建议设置为多少？为什么？

**答案**：2026 年唯一推荐的方式是 `MilvusClient(uri="...")`，旧版 ORM 风格（`connections.connect()` + `Collection()`）已废弃。生产环境 timeout 建议设置为 30-60 秒，因为默认 10 秒在 Load Collection、大数据量插入、建索引或跨可用区部署时经常超时。

---

## 第13章：旧版 ORM API vs 新版 MilvusClient 对照表

### 13.1 完整对照

| 操作 | 旧版 ORM（已废弃） | 新版 MilvusClient |
|---|---|---|
| 连接 | `connections.connect("default", host="...", port="19530")` | `MilvusClient(uri="http://...")` |
| 列出集合 | `utility.list_collections()` | `client.list_collections()` |
| 检查存在 | `utility.has_collection("name")` | `client.has_collection("name")` |
| 创建集合 | `Collection(name, schema)` | `client.create_collection(name, schema, index_params)` |
| 删除集合 | `utility.drop_collection("name")` | `client.drop_collection("name")` |
| 插入数据 | `collection.insert(data)` | `client.insert(collection_name="name", data=data)` |
| 搜索 | `collection.search(...)` | `client.search(collection_name="name", ...)` |
| 加载 | `collection.load()` | `client.load_collection("name")` |
| 释放 | `collection.release()` | `client.release_collection("name")` |
| 查询 | `collection.query(...)` | `client.query(collection_name="name", ...)` |
| 创建索引 | `collection.create_index(...)` | 在 `create_collection` 时传入 `index_params` |

### 13.2 为什么废弃 ORM 风格

1. **全局状态问题**：`connections.connect()` 创建全局连接，多线程/多协程容易出错
2. **API 分散**：操作散落在 `Collection` 类、`utility` 模块、`connections` 模块
3. **不易管理生命周期**：没有显式的 client 对象，难以做连接池和自动关闭

### 13.3 迁移示例

**旧版：**
```python
from pymilvus import connections, Collection, utility, FieldSchema, DataType

connections.connect("default", host="localhost", port="19530")
if utility.has_collection("docs"):
    utility.drop_collection("docs")

collection = Collection("docs", schema)
collection.create_index(field_name="vector", index_params={...})
collection.load()
results = collection.search(data=[[...]], ...)
```

**新版：**
```python
from pymilvus import MilvusClient, DataType

client = MilvusClient(uri="http://localhost:19530")
if client.has_collection("docs"):
    client.drop_collection("docs")

client.create_collection(collection_name="docs", schema=schema, index_params=index_params)
# 如果创建时传了 index_params，部分版本会自动 load
results = client.search(collection_name="docs", data=[[...]], ...)
```

### 本章测试题

**题目 14**：ORM 风格的 API 为什么被废弃？MilvusClient 相比它有什么核心优势？

**答案**：ORM 风格通过 `connections.connect()` 创建全局状态连接，多线程/多协程环境下容易冲突；API 散落在 `Collection`、`utility`、`connections` 多个模块中，使用不便；没有显式 client 对象，生命周期管理困难。MilvusClient 提供统一的 client 对象，所有操作通过方法调用完成，天然支持多线程/多协程，API 集中且生命周期可控。

---

## 第14章：Collection 创建与 Schema 定义

### 14.1 什么是 Collection

Collection（集合）是 Milvus 中**数据的逻辑容器**，类似于关系型数据库中的"表"。

一个 Collection 包含：
- Schema（字段定义）
- Index（索引定义）
- Partition（分区，可选）

### 14.2 Schema 定义（新版 API）

```python
from pymilvus import MilvusClient, DataType

client = MilvusClient(uri="http://localhost:19530")

# 1. 创建 Schema
schema = client.create_schema(
    auto_id=False,              # True = 自动生成 INT64 主键
    enable_dynamic_field=True,  # 允许插入未定义的字段
    description="企业知识库"
)

# 2. 添加字段
schema.add_field(
    field_name="id",
    datatype=DataType.VARCHAR,
    is_primary=True,
    max_length=100
)

schema.add_field(
    field_name="vector",
    datatype=DataType.FLOAT_VECTOR,
    dim=768  # 必须和 Embedding Model 输出维度一致
)

schema.add_field(
    field_name="text",
    datatype=DataType.VARCHAR,
    max_length=65535
)

schema.add_field(
    field_name="department",
    datatype=DataType.VARCHAR,
    max_length=100
)
```

### 14.3 关键参数说明

| 参数 | 说明 |
|---|---|
| `auto_id` | 是否自动生成主键。True 时 insert 不需要传 id 字段 |
| `enable_dynamic_field` | 是否允许动态字段。True 时可以插入 Schema 未定义的额外字段 |
| `is_primary` | 是否主键。每个 Collection 必须有且只有一个主键 |
| `dim` | 向量维度。创建后**不可修改** |
| `max_length` | VARCHAR 最大长度。超长会报错 |

### 14.4 创建带索引的 Collection

```python
# 准备索引参数
index_params = client.prepare_index_params()

# 向量索引（HNSW 推荐用于生产）
index_params.add_index(
    field_name="vector",
    index_type="HNSW",
    metric_type="COSINE",
    params={"M": 16, "efConstruction": 200}
)

# 标量索引（加速过滤）
index_params.add_index(
    field_name="department",
    index_type="INVERTED"
)

# 一键创建
client.create_collection(
    collection_name="enterprise_kb",
    schema=schema,
    index_params=index_params
)
```

### 14.5 小白理解

Collection 就像**Excel 工作表**：
- Schema = **表头**：定义了有哪些列（id、vector、text、department）
- Index = **目录/索引**：让你不用翻遍整本书就能快速找到内容
- auto_id = **自动编号**：不用自己填序号
- dim = **向量的长度**：每个向量固定多少个数字，不能变

### 本章测试题

**题目 15**：Collection 创建后，`dim`（向量维度）为什么不能修改？如果换了 Embedding Model 导致维度变化，应该怎么处理？

**答案**：`dim` 是 Schema 的核心属性，一旦创建即固化到 Collection 的元数据中，所有已存储的向量数据都按此维度存储和索引，修改会破坏数据一致性。如果 Embedding Model 变更导致维度变化，方案一：如果新模型支持 Matryoshka embeddings（如 OpenAI text-embedding-3 系列），可以截断向量到原有维度；方案二：更安全的做法是新建 Collection，用新维度重建 Schema，重新插入所有数据。

---

## 第15章：DataType 字段类型详解

### 15.1 完整类型列表

| DataType | 说明 | 示例 |
|---|---|---|
| `DataType.INT8` | 8 位有符号整数 | -128 ~ 127 |
| `DataType.INT16` | 16 位有符号整数 | -32768 ~ 32767 |
| `DataType.INT32` | 32 位有符号整数 | 普通整数 |
| `DataType.INT64` | 64 位有符号整数 | 长整数、时间戳 |
| `DataType.FLOAT` | 32 位浮点数 | 小数 |
| `DataType.DOUBLE` | 64 位浮点数 | 高精度小数 |
| `DataType.BOOL` | 布尔值 | True / False |
| `DataType.VARCHAR` | 变长字符串 | 需指定 `max_length` |
| `DataType.JSON` | JSON 对象 | 存嵌套结构 |
| `DataType.ARRAY` | 数组 | 需指定元素类型 |
| `DataType.FLOAT_VECTOR` | 32 位浮点向量 | 最常见的向量类型 |
| `DataType.FLOAT16_VECTOR` | 16 位半精度向量 | 省内存 |
| `DataType.BFLOAT16_VECTOR` | Brain Float 16 向量 | 省内存，精度损失小 |
| `DataType.SPARSE_FLOAT_VECTOR` | 稀疏向量 | 关键词搜索、BM25 |
| `DataType.BINARY_VECTOR` | 二进制向量 | 图像哈希、海明距离 |

### 15.2 向量字段类型的选择

| 类型 | 内存占用 | 精度 | 适用场景 |
|---|---|---|---|
| `FLOAT_VECTOR` | 基准（1x） | 最高 | 通用场景 |
| `FLOAT16_VECTOR` | 0.5x | 中等 | 内存敏感 |
| `BFLOAT16_VECTOR` | 0.5x | 较好 | 推荐替代 FLOAT16 |
| `SPARSE_FLOAT_VECTOR` | 极省（只存非零值） | 高 | 关键词/文本搜索 |
| `BINARY_VECTOR` | 0.03x（1/32） | 低 | 图像指纹、近似去重 |

### 15.3 VARCHAR 长度限制

```python
schema.add_field(
    field_name="text",
    datatype=DataType.VARCHAR,
    max_length=65535  # 最大值 65535
)
```

**注意：**
- VARCHAR 存储的是**字节数**不是字符数
- 中文字符通常占 3 字节（UTF-8）
- `max_length=65535` 实际能存约 2 万汉字
- 超长文本建议存外部存储（如对象存储），Milvus 只存摘要或 ID

### 15.4 JSON 字段

```python
schema.add_field(
    field_name="metadata",
    datatype=DataType.JSON
)

# 插入时
client.insert(collection_name="docs", data=[{
    "vector": [...],
    "metadata": {"author": "张三", "tags": ["AI", "RAG"]}
}])

# 查询时过滤
client.query(
    collection_name="docs",
    filter='metadata["author"] == "张三"'
)
```

### 本章测试题

**题目 16**：`VARCHAR` 的 `max_length=65535` 实际能存储多少个汉字？为什么？超长文本应该怎么处理？

**答案**：UTF-8 编码下每个汉字通常占 3 字节，所以 65535 字节约能存储 2 万汉字（65535 ÷ 3 ≈ 21845）。超长文本不应直接存入 Milvus VARCHAR 字段，建议将全文存储在外部存储（如对象存储、文件系统或 Elasticsearch），Milvus 中只存文档 ID、摘要或分块后的短文本片段。

---

## 第16章：Index（索引）类型总览

### 16.1 为什么向量需要索引

10 亿条 768 维向量，暴力计算距离需要：
- 每次查询：10 亿 × 768 次浮点运算
- 在 CPU 上：可能需要几分钟

有了 ANN 索引（Approximate Nearest Neighbor，近似最近邻），可以把搜索时间降到**毫秒级**，代价是牺牲一点点精度（召回率 90-99%）。

### 16.2 Milvus 支持的索引类型

| 索引类型 | 算法 | 特点 | 最佳场景 |
|---|---|---|---|
| **FLAT** | Brute Force（暴力搜索） | 100% 召回，最慢 | 小数据集（<10万）、精度要求 100% |
| **IVF_FLAT** | Inverted File Index + FLAT（倒排文件 + 暴力搜索） | 平衡速度/精度 | 通用场景，百万级 |
| **IVF_PQ** | Inverted File Index + Product Quantization（倒排文件 + 乘积量化） | 极省内存，速度中等 | 大规模、内存受限 |
| **IVF_SQ8** | Inverted File Index + Scalar Quantization 8-bit（倒排文件 + 8位标量量化） | 省内存，精度损失小 | 成本敏感的生产环境 |
| **HNSW** | Hierarchical Navigable Small World（分层导航小世界图） | 最快查询，高召回 | 生产默认，低延迟场景 |
| **DISKANN** | Disk-optimized Approximate Nearest Neighbor（磁盘优化近似最近邻） | 超大规模，内存+磁盘 | 十亿级以上 |
| **GPU_IVF_FLAT** | GPU-accelerated Inverted File Index + FLAT（GPU 加速倒排文件 + 暴力搜索） | GPU 并行 | 有 GPU 的批量查询 |
| **GPU_IVF_PQ** | GPU-accelerated IVF + Product Quantization（GPU 加速倒排文件 + 乘积量化） | GPU 并行 + 省内存 | GPU 环境大规模查询 |
| **GPU_CAGRA** | GPU Cuda Approximate Graph-based Nearest Neighbor Search（GPU 基于图的近似最近邻搜索） | GPU 最快 | NVIDIA A100/H100 |
| **AUTOINDEX** | 自动选择 | 免调参 | 快速上手，Milvus 自动选 |

### 16.3 索引创建时机

```python
# 方案一：创建 Collection 时一起创建（推荐）
client.create_collection(
    collection_name="docs",
    schema=schema,
    index_params=index_params  # ← 在这里
)

# 方案二：创建后单独创建（旧项目兼容）
client.create_index(
    collection_name="docs",
    index_params=index_params
)
```

### ⚠️ 本章重难点

- **重点**：FLAT、HNSW、IVF_FLAT、IVF_PQ、IVF_SQ8 的适用场景差异。Cohere1M 基准中 HNSW 内存 3.24 GB、IVF_PQ 仅 0.375 GB，这个数量级差异是生产选型的核心依据。
- **难点**：IVF_PQ 的召回率（70-80%）是否可接受，取决于业务对精度的容忍度。如果不可接受，需要在 IVF_PQ 后加一层精确 rerank。

### 本章测试题

**题目 17**：FLAT、HNSW、IVF_PQ 三种索引分别适合什么场景？在 Cohere1M 基准中它们的内存占用分别是多少？

**答案**：FLAT 适合小数据集（<10万）且要求 100% 召回率的场景，因为暴力搜索无精度损失。HNSW 是生产环境默认选择，QPS 最高（1885）、延迟最低（p99 5.4ms），但内存占用最大（3.24 GB，约原始数据的 1.5-2 倍）。IVF_PQ 适合超大规模、内存受限场景，内存仅 0.375 GB（约原始数据的 0.12 倍），但召回率较低（70-80%）且查询延迟较高。

---

## 第17章：HNSW（Hierarchical Navigable Small World，分层导航小世界）索引详解

### 17.1 什么是 HNSW

HNSW（Hierarchical Navigable Small World，分层导航小世界）是一种**图索引算法**。

**核心思想：**
- 把向量看作图上的点
- 相似的向量之间连边
- 查询时，从某个入口点开始，沿着边"跳"到离目标最近的邻居
- 多建几层图（分层），上层稀疏（快速定位大致区域），下层密集（精细搜索）

### 17.2 HNSW 参数

```python
index_params.add_index(
    field_name="vector",
    index_type="HNSW",
    metric_type="COSINE",
    params={
        "M": 16,           # 每个节点的最大连接数
        "efConstruction": 200  # 建图时的搜索范围
    }
)
```

| 参数 | 说明 | 推荐值 |
|---|---|---|
| `M` | 每个节点的最大邻居数。越大图越稠密，搜索越快但内存越多 | 8-64，默认 16 |
| `efConstruction` | 建图时的候选集大小。越大图质量越高，建图越慢 | 64-512，默认 200 |

### 17.3 搜索参数

```python
results = client.search(
    collection_name="docs",
    data=[[...]],
    limit=10,
    search_params={"ef": 64}  # 搜索时的候选集大小
)
```

| 参数 | 说明 | 推荐值 |
|---|---|---|
| `ef` | 搜索时的候选集大小。越大召回率越高，速度越慢 | ≥ limit，默认 64 |

### 17.4 HNSW 的优缺点

**优点：**
- 查询速度最快（QPS 是 IVF 的 7-9 倍）
- 召回率最高（98-99%）
- 不需要训练（IVF 需要聚类训练）

**缺点：**
- 内存占用大（约原始数据的 1.5-2 倍）
- 建图慢（>1200 秒，百万级数据）
- 更新困难（不适合频繁增删改的场景）

### 17.5 2026 年基准数据

Cohere1M 数据集测试：

| 指标 | HNSW |
|---|---|
| QPS | 1,885 |
| p99 延迟 | 5.4 ms |
| 召回率 | ~94.4% |
| 内存 | 3.24 GB |

来源：Milvus Blog, "A Brief Introduction to the ScaNN Index"（2026 年 1 月）

### 17.6 小白理解

HNSW 就像**地铁换乘图**：
- 城市很大，你要从 A 到 B
- 最上层是高铁（只停大站），快速确定大致方向
- 中间层是地铁（站多一些），缩小范围
- 最下层是步行地图（所有路都连），精确找到目的地
- `M` = 每个地铁站连接多少条线路（越多越方便但地图越复杂）
- `efConstruction` = 建地铁图时考察多少候选站点（考察越多图越精确但建得越慢）

### ⚠️ 本章重难点

- **重点**：HNSW 的三个核心参数 M、efConstruction、ef 的物理含义。M=16 是内存和速度的平衡点；efConstruction=200 保证建图质量；ef=64 保证搜索召回。
- **难点**：HNSW 更新困难。频繁增删改的 Collection 不适合 HNSW，因为每次更新后图结构会退化，需要频繁重建。此时应考虑 IVF_PQ（建图快）。

### 本章测试题

**题目 18**：HNSW 的 `M`、`efConstruction`、`ef` 三个参数分别影响什么？调大它们分别有什么代价？

**答案**：`M` 控制每个节点的最大邻居数，调大会让图更稠密，查询更快但内存占用增加（1.5-2 倍原始数据）。`efConstruction` 控制建图时的候选集大小，调大会提高图质量（召回率）但显著增加建图时间（可能超过 1200 秒）。`ef` 控制搜索时的候选集大小，调大会提高召回率但降低查询速度（QPS 下降）。

---

## 第18章：IVF 系列索引详解

### 18.1 IVF 的基本思想

IVF（Inverted File Index，倒排文件索引）的基本步骤：
1. **聚类（Clustering）**：把所有向量用 K-Means 分成 N 个簇（cluster）
2. **建倒排表**：每个簇有一个中心点，记录这个簇里有哪些向量
3. **搜索**：先找到离查询向量最近的几个簇中心，然后只在这些簇里暴力搜索

这样不需要搜全部数据，只搜"最可能"的几个簇，速度大幅提升。

### 18.2 IVF_FLAT（Inverted File Index + FLAT，倒排文件 + 暴力搜索）

```python
index_params.add_index(
    field_name="vector",
    index_type="IVF_FLAT",
    metric_type="COSINE",
    params={"nlist": 128}  # 簇的数量
)
```

**搜索参数：**
```python
search_params = {"nprobe": 8}  # 搜索时查几个簇
```

| 参数 | 说明 | 推荐值 |
|---|---|---|
| `nlist` | 聚类簇数。越多内存越大，搜索越精确 | 4×sqrt(N)，N 是数据量 |
| `nprobe` | 搜索时查几个簇。越多越精确越慢 | 1-256，默认 8 |

**特点：**
- 簇内是暴力搜索，召回率高（95-99%）
- 速度中等（IVF_FLAT QPS ~266 vs HNSW ~1885）
- 内存占用接近原始数据（1x）

### 18.3 IVF_PQ（Inverted File Index + Product Quantization，倒排文件 + 乘积量化）

PQ（Product Quantization）是一种**向量压缩技术**：
- 把高维向量分成若干子向量
- 每个子向量用聚类中心近似表示
- 原向量变成一组短编码（如 8 字节代替 3072 字节）

```python
index_params.add_index(
    field_name="vector",
    index_type="IVF_PQ",
    metric_type="COSINE",
    params={"nlist": 128, "m": 16, "nbits": 8}
)
```

| 参数 | 说明 |
|---|---|
| `m` | 子向量数量。dim 必须能被 m 整除 |
| `nbits` | 每个子向量的编码位数。默认 8 |

**特点：**
- 极省内存（约原始数据的 0.12 倍）
- 召回率较低（70-80%，标准配置）
- 适合超大规模或内存受限场景

### 18.4 IVF_SQ8（Inverted File Index + Scalar Quantization 8-bit，倒排文件 + 8位标量量化）

SQ8（Scalar Quantization）把每个 float32 压缩成 8 位整数：
- 原值：32 位浮点（4 字节）
- 压缩后：8 位整数（1 字节）
- 压缩比：4x

```python
index_params.add_index(
    field_name="vector",
    index_type="IVF_SQ8",
    metric_type="COSINE",
    params={"nlist": 128}
)
```

**特点：**
- 省内存（0.3 倍原始数据）
- 召回率损失小（仅 2-3%）
- 成本优化的首选方案

### 18.5 IVF 系列对比

| 特性 | IVF_FLAT | IVF_SQ8 | IVF_PQ |
|---|---|---|---|
| 内存占用 | 1.0x | 0.3x | 0.12x |
| 召回率 | 95-99% | ~93-96% | 70-80% |
| QPS | 266 | 较快 | 208 |
| 建索引时间 | 中等 | 中等 | ~200s（最快） |
| 最佳场景 | 通用/过滤搜索 | 成本优化 | 超大规模 |

### 18.6 小白理解

IVF 就像**图书馆的分类系统**：
- 先把所有书按主题分成 N 个书架（K-Means 聚类，nlist 个簇）
- 找书时，先看目录找到最相关的几个书架（查最近的簇中心）
- 只去这几个书架找（nprobe 个簇），不去全馆

**IVF_FLAT**：书架上的书是完整的，找到书架后逐本翻看（精确但慢）
**IVF_SQ8**：书被压缩成小册子，每本只有摘要（省空间，略损失精度）
**IVF_PQ**：每本书被拆成几部分，每部分用代号表示（极省空间，但更难辨认）

### ⚠️ 本章重难点

- **重点**：IVF 的基本思想——先聚类再搜最近簇。nlist（簇数）和 nprobe（搜索簇数）的调参关系：`nprobe = nlist / 16`。
- **难点**：PQ 的 `m` 参数要求 `dim % m == 0`。如果 dim=768，m 可以取 16（768÷16=48），但不能取 7。这个约束在 Schema 设计时就要考虑。

### 本章测试题

**题目 19**：IVF_PQ 的 `m` 参数是什么意思？设置时有什么约束？

**答案**：`m` 是乘积量化（Product Quantization）中子向量的数量，表示把原始高维向量切分成 m 个子向量，每个子向量独立量化。设置时的约束是向量维度 dim 必须能被 m 整除。例如 dim=768，m 可以取 16（768÷16=48），但不能取 7（768÷7 不是整数）。

---

## 第19章：GPU 索引与 DiskANN

### 19.1 GPU_IVF_FLAT / GPU_IVF_PQ（GPU-accelerated Inverted File Index + FLAT / + Product Quantization，GPU 加速倒排文件 + 暴力搜索 / + 乘积量化）

Milvus 支持用 NVIDIA GPU 加速 IVF 索引：

```python
index_params.add_index(
    field_name="vector",
    index_type="GPU_IVF_FLAT",
    metric_type="COSINE",
    params={"nlist": 1024}
)
```

**特点：**
- GPU 并行处理大批量查询
- 适合批量任务（如离线索引构建）
- 需要 NVIDIA 显卡和 CUDA

### 19.2 GPU_CAGRA（GPU Cuda Approximate Graph-based Nearest Neighbor Search，GPU 基于 CUDA 的近似图最近邻搜索）

GPU_CAGRA 是 NVIDIA 为 GPU 优化的图索引：

```python
index_params.add_index(
    field_name="vector",
    index_type="GPU_CAGRA",
    metric_type="COSINE",
    params={
        "intermediate_graph_degree": 64,
        "graph_degree": 32
    }
)
```

**2026 年研究发现：**
- GPU_CAGRA 相比 CPU HNSW，吞吐量仅提升 1.04 倍
- 但占用 70GB GPU 内存
- 结论：对于 RAG 场景，GPU 内存更适合留给 LLM 推理，而不是向量索引

来源：arXiv:2603.10765（2026 年 3 月）

### 19.3 DiskANN

DiskANN 是微软研究院开发的**磁盘感知图索引**：
- 数据存在磁盘上，只把索引结构加载到内存
- 支持**十亿级**向量的单机搜索
- 查询时通过预取和缓存减少磁盘 IO

**适用场景：**
- 向量数据太大，内存放不下
- 查询延迟要求不极端（可以接受几十毫秒）
- 单机构建超大规模索引

### 19.4 2026 年 GPU 索引建议

- **有 GPU 但数据量 < 1 亿**：用 CPU HNSW 即可，GPU 留给模型推理
- **数据量 > 10 亿，批量查询为主**：考虑 GPU_IVF_PQ
- **内存极度受限，延迟要求不高**：考虑 DiskANN

### 本章测试题

**题目 20**：2026 年研究发现，RAG 场景中使用 GPU_CAGRA 相比 CPU HNSW 的 ROI 如何？实际建议是什么？

**答案**：arXiv:2603.10765（2026 年 3 月）的研究表明，GPU_CAGRA 相比 CPU HNSW 的吞吐量仅提升约 1.04 倍，但需要占用约 70GB GPU 内存。考虑到 RAG 场景中 GPU 内存更适合分配给 LLM 推理（模型加载和生成），使用 GPU 做向量索引的 ROI 很低。实际建议是：有 GPU 但数据量 < 1 亿时，用 CPU HNSW 即可，把 GPU 留给模型推理；只有在超大规模（>10 亿）批量查询场景下才考虑 GPU_IVF_PQ。

---

## 第20章：Metric Types（度量方式）详解

### 20.1 什么是 Metric Type

Metric Type 定义了**两个向量有多"像"**的计算方式。不同的场景需要不同的度量方式。

### 20.2 支持的 Metric Types

| Metric Type | 中文 | 公式 | 适用场景 |
|---|---|---|---|
| **COSINE** | 余弦相似度 | cos(θ) = (A·B) / (|A| |B|) | 文本语义搜索（最常用） |
| **L2** | 欧氏距离 | |A - B|₂ = √Σ(Aᵢ - Bᵢ)² | 图像相似度、空间距离 |
| **IP** | 内积 | A·B = ΣAᵢBᵢ | 推荐系统、已归一化向量 |
| **HAMMING** | 海明距离 | 不同位数的个数 | 二进制向量 |
| **JACCARD** | 杰卡德距离 | 1 - |A∩B| / |A∪B| | 集合相似度 |
| **BM25** | BM25 评分 | 基于 TF-IDF 的文本相关性 | 稀疏向量关键词搜索 |

### 20.3 COSINE（余弦相似度）——文本搜索首选

```
cos(θ) = (A · B) / (|A| × |B|)
```

**特点：**
- 只关心方向，不关心长度（自动归一化）
- 取值范围：-1（完全相反）到 1（完全相同）
- 适合文本 Embedding（OpenAI、BGE、M3E 等模型默认输出）

**适用：**
- 问答系统、RAG、语义搜索
- 任何使用预训练语言模型生成向量的场景

### 20.4 L2（欧氏距离）——图像搜索首选

```
L2(A, B) = √(Σ(Aᵢ - Bᵢ)²)
```

**特点：**
- 考虑绝对距离
- 值越小越相似
- 适合图像、音频等特征向量

### 20.5 IP（内积）——推荐系统

```
IP(A, B) = Σ(Aᵢ × Bᵢ)
```

**特点：**
- 值越大越相似
- 如果向量已经归一化，IP = COSINE
- 推荐系统中用户向量和物品向量通常用 IP

### 20.6 如何选择

```
文本语义搜索（OpenAI Embedding、BGE） → COSINE
图像相似度搜索 → L2
推荐系统（已归一化）→ IP 或 COSINE
关键词/BM25 搜索 → BM25
二进制特征（图像指纹）→ HAMMING
集合相似度 → JACCARD
```

### 20.7 注意事项

**一旦创建 Collection，Metric Type 不可更改！**

```python
# 创建时必须选对
schema.add_field(
    field_name="vector",
    datatype=DataType.FLOAT_VECTOR,
    dim=768
)

index_params.add_index(
    field_name="vector",
    index_type="HNSW",
    metric_type="COSINE"  # ← 选了就改不了
)
```

如果选错了，只能删了 Collection 重建。

### 本章测试题

**题目 21**：COSINE、L2、IP 三种 Metric Type 分别最适合什么场景？如果向量已经做了归一化，COSINE 和 IP 有什么关系？

**答案**：COSINE（余弦相似度）最适合文本语义搜索，因为它只关心向量方向不关心长度，与预训练语言模型（OpenAI、BGE 等）的输出特性匹配。L2（欧氏距离）适合图像、音频等特征向量的相似度搜索。IP（内积）适合推荐系统，用户向量与物品向量的匹配通常使用内积。如果向量已经归一化（模长为 1），则 COSINE = IP，因为 cos(θ) = (A·B)/(|A||B|) = A·B（当 |A|=|B|=1 时）。

---

## 第21章：向量搜索参数调优

### 21.1 搜索 API 完整参数

```python
results = client.search(
    collection_name="docs",
    data=[[0.1, 0.2, ...]],      # 查询向量
    limit=10,                     # 返回多少条
    output_fields=["text", "id"], # 返回哪些字段
    filter='department == "HR"', # 标量过滤条件
    search_params={
        "metric_type": "COSINE",
        "params": {"ef": 64}     # 索引特定参数
    }
)
```

### 21.2 HNSW 搜索调优

| 参数 | 效果 | 建议 |
|---|---|---|
| `ef` | 候选集大小 | 越大召回率越高。建议 `ef ≥ limit`，默认 64 |
| `limit` | 返回数量 | RAG 场景通常 3-10 |

调优公式：
```
ef = max(64, limit × 2)
```

### 21.3 IVF 搜索调优

| 参数 | 效果 | 建议 |
|---|---|---|
| `nprobe` | 查几个簇 | 越多越精确。建议 `nprobe = nlist / 16` |

例如 `nlist=128`，则 `nprobe=8`。

### 21.4 召回率 vs 速度的平衡

```
高召回率 + 慢速度  → 增大 ef（HNSW）或 nprobe（IVF）
低召回率 + 快速度  → 减小 ef 或 nprobe
```

**生产环境建议：**
- 先用默认值跑 benchmark
- 测量召回率（Recall@K）
- 如果召回率 < 90%，逐步增大参数
- 如果速度太慢，逐步减小参数

### 21.5 批量搜索优化

```python
# 一次搜多个向量，比多次单查快很多
results = client.search(
    collection_name="docs",
    data=[
        [0.1, 0.2, ...],  # 查询 1
        [0.3, 0.4, ...],  # 查询 2
        [0.5, 0.6, ...],  # 查询 3
    ],
    limit=10
)
```

### 本章测试题

**题目 22**：HNSW 搜索时 `ef` 参数和 `limit` 参数的关系是什么？给出一个生产环境的调优公式。

**答案**：`ef` 是搜索时的候选集大小，`limit` 是最终返回的结果数量。`ef` 必须大于等于 `limit`，否则搜索质量会严重下降。生产环境的调优公式为：`ef = max(64, limit × 2)`。如果召回率不足，可以逐步增大 ef；如果延迟过高，可以逐步减小 ef。

---

## 第22章：标量过滤与混合搜索

### 22.1 什么是标量过滤

标量过滤（Scalar Filtering）是在向量搜索的同时，对非向量字段做条件筛选。

**示例：**
- "找和这段代码语义相似的文档，但只搜技术部的"
- "找和这个问题相关的知识，但只搜 2024 年的"

### 22.2 过滤语法

```python
# 等于
filter='department == "HR"'

# 不等于
filter='department != "HR"'

# 范围
filter='year >= 2020 && year <= 2024'

# 包含（数组）
filter='tags in ["AI", "ML"]'

# 逻辑组合
filter='department == "HR" && year >= 2023'

# JSON 字段
filter='metadata["author"] == "张三"'
```

### 22.3 过滤对性能的影响

**2026 年研究发现：**
- 对于**低选择性过滤**（过滤后还剩很多数据），IVF_FLAT 可能比 HNSW 更快
- 因为 IVF_FLAT 的 partition-based 结构天然适合先过滤再搜索
- HNSW 的 graph 结构在过滤时会"破坏"图的连通性，导致搜索质量下降

来源：arXiv:2602.11443（2026 年 2 月，Filtered ANN Search 论文）

### 22.4 给标量字段加索引

```python
# 给常用过滤字段加 INVERTED 索引，加速过滤
index_params.add_index(
    field_name="department",
    index_type="INVERTED"
)
```

如果不加索引，Milvus 会在过滤时逐个比较，速度很慢。

### 22.5 混合搜索（Hybrid Search）

混合搜索 = Dense Vector（语义）+ Sparse Vector（关键词）同时搜索：

```python
# 创建两个向量字段
schema.add_field("dense_vector", DataType.FLOAT_VECTOR, dim=768)
schema.add_field("sparse_vector", DataType.SPARSE_FLOAT_VECTOR)

# 分别建索引
index_params.add_index("dense_vector", index_type="HNSW", metric_type="COSINE")
index_params.add_index("sparse_vector", index_type="SPARSE_INVERTED_INDEX", metric_type="BM25")

# 混合搜索（需要自行做结果融合，如 RRF）
# Milvus 2.5+ 支持原生 hybrid search API
```

混合搜索对 RAG 非常重要：
- Dense Vector 捕获语义（"人工智能" ≈ "AI"）
- Sparse Vector 捕获精确匹配（产品编号、人名、术语）

### ⚠️ 本章重难点

- **重点**：标量过滤在向量搜索中的性能影响。2026 年研究表明，低选择性过滤（过滤后仍剩大量数据）时，IVF_FLAT 可能比 HNSW 更快。
- **难点**：混合搜索（dense + sparse）需要自行实现结果融合（如 RRF），Milvus 2.5+ 的原生 hybrid search 还在发展中。本项目选择在应用层做融合，而非依赖 Milvus 原生能力。

### 本章测试题

**题目 23**：2026 年研究发现，带 metadata filter 的查询中，什么情况下 IVF_FLAT 可能比 HNSW 更快？原因是什么？

**答案**：在低选择性过滤场景（过滤后仍然剩下大量数据）中，IVF_FLAT 可能比 HNSW 更快。原因是 IVF_FLAT 的 partition-based（分区）结构天然适合先过滤再搜索；而 HNSW 的 graph 结构在过滤时会破坏图的连通性，导致搜索结果质量下降。来源：arXiv:2602.11443（2026 年 2 月）。

---

## 第23章：Consistency Level（一致性级别）

### 23.1 什么是 Consistency Level

Milvus 是分布式系统，写入的数据不会立刻被所有节点看到。Consistency Level 定义了**写入后多久能被读到**。

### 23.2 四种级别

| 级别 | 名称 | 含义 | 适用场景 |
|---|---|---|---|
| **Strong** | 强一致性 | 写入立即可见，保证所有查询读到最新数据 | 金融、关键业务 |
| **Bounded Staleness** | 有界旧值 | 数据可能在一定时间内不是最新，但会追上 | 大多数生产环境 |
| **Session** | 会话一致性 | 同一会话的写入立即可见，其他会话可能延迟 | 用户个人操作 |
| **Eventually** | 最终一致性 | 不保证即时可见，但最终会一致 | 日志、监控、对实时性要求低 |

### 23.3 如何设置

```python
# 创建 Collection 时指定
client.create_collection(
    collection_name="docs",
    schema=schema,
    consistency_level="Bounded"  # Strong / Bounded / Session / Eventually
)

# 搜索时覆盖
results = client.search(
    collection_name="docs",
    data=[[...]],
    consistency_level="Strong"
)
```

### 23.4 性能影响

| 级别 | 查询延迟 | 吞吐量 | 数据新鲜度 |
|---|---|---|---|
| Strong | 最高 | 最低 | 最新 |
| Bounded | 中等 | 中等 | 略有延迟 |
| Session | 低 | 高 | 会话内最新 |
| Eventually | 最低 | 最高 | 可能有延迟 |

**默认推荐：Bounded Staleness**，在大多数场景下是性能和一致性的最佳平衡。

### 23.5 踩坑点

Milvus 2.6 早期版本有一个 bug：在 Compaction 期间，Strong 一致性请求会超时，因为 `tsafe` 推进被阻塞了。已在 2.6.x 后续版本修复。

来源：GitHub Issue #46222

### ⚠️ 本章重难点

- **重点**：四种 Consistency Level 的延迟/吞吐量/新鲜度权衡。生产默认推荐 Bounded Staleness。
- **难点**：Milvus 2.6 早期版本的 Strong Consistency 在 Compaction 期间会超时（tsafe 推进被阻塞），需要升级到 2.6.x 后续版本。

### 本章测试题

**题目 24**：Bounded Staleness 和 Strong Consistency 各适合什么场景？为什么生产环境默认推荐 Bounded Staleness？

**答案**：Strong Consistency 适合金融、关键业务等必须读到最新数据的场景，但代价是最高延迟和最低吞吐量。Bounded Staleness 适合大多数生产环境，它在数据新鲜度和查询性能之间取得了平衡——数据可能在短时间内不是绝对最新，但会迅速追上，且查询延迟和吞吐量都优于 Strong。Session 适合用户个人操作（同一会话写入立即可见），Eventually 适合日志监控等对实时性要求极低的场景。

---

## 第24章：RBAC 权限控制

### 24.1 什么是 RBAC

RBAC（Role-Based Access Control，基于角色的访问控制）允许你控制谁能访问哪些 Collection、能做什么操作。

### 24.2 核心概念

| 概念 | 说明 |
|---|---|
| **User** | 用户，对应一个用户名和密码 |
| **Role** | 角色，一组权限的集合 |
| **Privilege** | 权限，如 Search、Insert、Delete 等 |
| **Object** | 操作对象，如 Collection、Partition |

### 24.3 创建用户和角色

```python
# 创建用户
client.create_user(user_name="analyst", password="SecurePass123!")

# 创建角色
client.create_role(role_name="read_only")

# 给角色授权（对特定 Collection 的搜索权限）
client.grant_privilege(
    role_name="read_only",
    object_type="Collection",
    object_name="enterprise_kb",
    privilege="Search"
)

# 把角色赋给用户
client.grant_role(user_name="analyst", role_name="read_only")
```

### 24.4 内置角色

Milvus 提供几个内置角色：

| 角色 | 权限 |
|---|---|
| **admin** | 所有权限 |
| **db_admin** | 数据库管理权限 |
| **read_only** | 只读权限（Search、Query） |
| **read_write** | 读写权限 |

### 24.5 生产建议

1. **不要用 root 用户跑应用**：创建专用只读/读写用户
2. **按 Collection 隔离**：不同业务用不同 Collection，分别授权
3. **定期轮换密码**：特别是生产环境
4. **启用 TLS**：外网访问时必须加密

### ⚠️ 本章重难点

- **重点**：RBAC 的核心是 User → Role → Privilege 三级关系。生产环境必须用专用用户（非 root）跑应用，遵循最小权限原则。
- **难点**：权限变更不立即生效时，可能是 Milvus 的权限缓存导致的，需要等待缓存过期或重启 Proxy。

### 本章测试题

**题目 25**：Milvus RBAC 中的 User、Role、Privilege 三者是什么关系？生产环境为什么不能用 root 用户跑应用？

**答案**：User 是具体用户（账号密码），Role 是一组权限的集合，Privilege 是具体的操作权限（如 Search、Insert）。关系是：一个 User 可以被赋予一个或多个 Role，一个 Role 包含多个 Privilege。生产环境不能用 root 用户跑应用，因为 root 拥有所有权限，一旦应用被攻击或出现漏洞，攻击者可以对所有 Collection 执行任意操作（删数据、改 Schema）。正确的做法是为每个应用创建专用用户，只授予必要的最小权限（如只读用户只给 Search 权限）。

---

## 第25章：Attu 可视化工具使用

### 25.1 什么是 Attu

Attu 是 Milvus 的官方图形化管理工具，提供 Web UI 来：
- 查看 Collection 列表和 Schema
- 执行向量搜索和查询
- 监控系统状态
- 管理用户和权限

### 25.2 安装与启动

**Docker 方式（推荐）：**

```bash
# 启动 Attu，连接到本地 Milvus
docker run -p 8000:3000 \
  -e MILVUS_URL=host.docker.internal:19530 \
  zilliz/attu:v2.4

# 访问 http://localhost:8000
```

**注意端口冲突：**
- Attu 容器内部监听 3000 端口
- 映射到宿主机的 8000 端口
- 如果 8000 被占用，改为其他端口如 8080：`-p 8080:3000`

### 25.3 Attu 功能一览

| 功能 | 说明 |
|---|---|
| **Collections** | 查看所有 Collection、Schema、索引 |
| **Vector Search** | 图形化执行向量搜索 |
| **Query** | 用过滤条件查询数据 |
| **System View** | 查看各节点状态、资源使用 |
| **Users** | 管理 RBAC 用户和角色 |

### 25.4 连接方式

| 场景 | MILVUS_URL |
|---|---|
| Milvus 在宿主机（Docker 外）| `host.docker.internal:19530` |
| Milvus 在另一个容器 | 容器名：`milvus-standalone:19530` |
| Zilliz Cloud | `https://in01-xxx.vectordb.zillizcloud.com:19538` |

### 25.5 我们项目的配置

```bash
# 如果宿主机 8000 被 Python 进程占用，改用 8080
docker run -p 8080:3000 \
  -e MILVUS_URL=host.docker.internal:19530 \
  zilliz/attu:v2.4

# 访问 http://localhost:8080
```

### 本章测试题

**题目 26**：如果宿主机 8000 端口已被占用，Attu 的 Docker 启动命令应该如何修改？`MILVUS_URL` 在不同部署场景下应该怎么填？

**答案**：如果 8000 被占用，将端口映射改为 `-p 8080:3000`（或其他可用端口），然后访问 `http://localhost:8080`。`MILVUS_URL` 的填写方式：Milvus 在宿主机（Docker 外）时填 `host.docker.internal:19530`；Milvus 在另一个 Docker 容器时填容器名如 `milvus-standalone:19530`；连接 Zilliz Cloud 时填完整的 HTTPS 地址如 `https://in01-xxx.vectordb.zillizcloud.com:19538`。

---

## 第26章：踩坑点一——连接与超时

### 26.1 症状：Fail connecting to server on 127.0.0.1:19530

```
grpc.FutureTimeoutError: Fail connecting to server on 127.0.0.1:19530
```

**排查清单：**

1. **Milvus 是否在运行？**
```bash
docker ps | grep milvus
# 或
lsof -i :19530
```

2. **地址和端口对不对？**
```python
# 如果 Milvus 在 Docker 里，宿主机连接用 localhost:19530
# 如果 Milvus 在宿主机，容器内连接用 host.docker.internal:19530
```

3. **防火墙是否放行？**
```bash
# 测试连通性
telnet localhost 19530
```

### 26.2 症状：RPC error: deadline exceeded

**根因与修复：**

| 根因 | 修复 |
|---|---|
| 客户端超时太短 | `MilvusClient(uri="...", timeout=60)` |
| 服务端过载 | 扩容 QueryNode，增加 CPU/内存 |
| etcd 延迟 | 检查 etcd 磁盘空间和 fsync 延迟 |
| 网络分区 | 检查节点间网络连通性 |

### 26.3 症状：Load Collection 卡死

**常见原因：**
1. Collection 太大，内存不够 → 加 QueryNode 或换 IVF_PQ 索引
2. etcd schema 版本未初始化 → 重启 QueryCoord/QueryNode
3. 外部 Collection 列映射错误 → 检查 Parquet 列名

### 26.4 生产建议

1. **客户端超时 ≥30 秒**：默认 10 秒在负载高时不一定够
2. **监控 etcd 磁盘**：etcd 满会导致整个集群不可用
3. **Load Collection 前检查索引**：没有索引的 Collection 加载会很慢

### ⚠️ 本章重难点

- **重点**：连接超时排查四步法——客户端超时、服务端负载、etcd 健康、网络分区。生产环境 timeout 必须 ≥30 秒。
- **难点**：Load Collection 卡死的原因往往不是"Collection 太大"，而是 etcd schema 版本未初始化（`current schema version 0`）。此时需要滚动重启 QueryCoord/QueryNode。

### 本章测试题

**题目 27**：生产环境出现 `RPC error: deadline exceeded`，应该从哪几个维度排查？

**答案**：四个维度：1）客户端超时设置是否过短（建议改为 30-60 秒）；2）服务端是否过载（检查 QueryNode CPU/内存使用率，必要时扩容）；3）etcd 是否健康（检查磁盘空间、fsync 延迟，etcd 问题会级联导致 Milvus 各种超时）；4）网络是否分区（检查节点间网络连通性、防火墙规则）。

---

## 第27章：踩坑点二——Schema 与维度不匹配

### 27.1 症状：DataTypeMismatch

```
ParamException: The input data type is inconsistent with defined schema
```

**排查：**
```python
# 1. 打印 Schema 检查
print(client.describe_collection("docs"))

# 2. 检查插入数据的类型
for field in data[0].keys():
    print(f"{field}: {type(data[0][field])}")
```

### 27.2 症状：Dimension mismatch

```
ParamException: Dimension mismatch
```

**这是 2026 年最常见的开发者错误！**

**场景：** 你之前用 `text-embedding-ada-002`（1536 维），现在换成 `bge-m3`（1024 维），但 Collection 还是 1536 维。

**修复：**
```python
# 方案一：如果新模型支持 Matryoshka 嵌入（如 OpenAI text-embedding-3）
# 可以截断到原有维度
embedding = embedding[:768]  # 截断

# 方案二：重建 Collection（蓝绿部署）
client.drop_collection("docs_old")
client.create_collection("docs_new", new_schema_with_correct_dim)
# 重新插入所有数据
```

### 27.3 症状：Schema version changed（集群恢复后）

etcd Pod 故障恢复后，QueryNode 可能卡在 `current schema version 0`：
- 导致 Load Collection 卡 20+ 分钟
- 需要滚动重启 QueryCoord/QueryNode

来源：GitHub Issue #46222

### 27.4 预防建议

1. **CI/CD 中加入维度校验**：
```python
actual_dim = len(embedding)
expected_dim = collection_schema.fields["vector"].params["dim"]
assert actual_dim == expected_dim, f"维度不匹配: {actual_dim} != {expected_dim}"
```

2. **VARCHAR 长度检查**：
```python
text = text[:max_length]  # 截断到 Schema 定义的 max_length
```

3. **版本对齐**：升级 Milvus Server 时，同步升级 pymilvus SDK

### ⚠️ 本章重难点

- **重点**：Dimension mismatch 是 2026 年最常见的 Milvus 开发者错误。Schema 的 dim 一旦创建不可更改。
- **难点**：解决方案不是"改 dim"，而是预先设计兼容策略——新模型支持 Matryoshka 时截断到原维度，不支持时只能重建 Collection。

### 本章测试题

**题目 28**：Embedding Model 从 768 维换到 1024 维后插入数据报 `Dimension mismatch`，有哪些解决方案？

**答案**：方案一：如果新模型支持 Matryoshka embeddings（如 OpenAI text-embedding-3 系列），可以将新向量截断到原有维度（如取前 768 维），无需重建 Collection。方案二：更安全的做法是新建 Collection，用 1024 维重建 Schema，然后重新插入所有历史数据（蓝绿部署）。方案三：如果旧数据不重要，可以直接删除旧 Collection 重建。无论如何，Schema 的 dim 一旦创建不可修改。

---

## 第28章：踩坑点三——版本兼容与运维

### 28.1 版本兼容矩阵

| Milvus Server | 推荐 pymilvus | 推荐 Java SDK | 推荐 Go SDK |
|---|---|---|---|
| v2.6.13+ | ≥2.6.10 | ≥2.6.16 | ≥2.6.1 |
| v2.5.x | ≥2.5.0 | ≥2.5.0 | ≥2.5.0 |

**版本不对齐会导致：**
- 序列化错误
- Schema 解析失败
- 新 API 不可用

### 28.2 动态字段升级坑（2.5 → 2.6）

如果在 Milvus 2.5 创建了 `enable_dynamic_field=True` 的 Collection，升级到 2.6 后 insert/upsert 可能报错：

```
the length of valid_data of field($meta) is wrong
```

**修复：** 升级到 Milvus 2.6.13+。

来源：GitHub Issue #48637

### 28.3 WAL 所有权变更超时（2.6.13 以下）

Streaming Node 之间的 WAL 交接可能导致无界消息回放，搜索超时 14+ 分钟。

**修复：** 升级到 ≥2.6.13。

### 28.4 运维检查清单

| 检查项 | 命令 / 方法 |
|---|---|
| 查看版本 | `client.get_server_version()` |
| 查看 Collection 列表 | `client.list_collections()` |
| 查看 Collection 状态 | `client.get_load_state("docs")` |
| 查看节点健康 | Attu System View |
| etcd 磁盘 | `df -h`（etcd 所在机器） |
| Segment 数量 | 太多 segment 会导致查询慢，触发 compaction |

### 28.5 快速诊断命令

```python
# 1. 连接诊断
print(client.get_server_version())
print(client.list_collections())

# 2. Collection 诊断
print(client.describe_collection("docs"))
print(client.get_load_state("docs"))

# 3. 查询节点数
collection = client.describe_collection("docs")
print(f"Shards: {collection.get('shards_num', 'unknown')}")
```

### ⚠️ 本章重难点

- **重点**：版本对齐——升级 Milvus Server 时必须同步升级 pymilvus SDK，否则会出现序列化错误或 Schema 解析失败。
- **难点**：Milvus 2.5 → 2.6 的动态字段兼容性问题（`the length of valid_data of field($meta) is wrong`），需要升级到 2.6.13+ 修复。

### 本章测试题

**题目 29**：Milvus 从 2.5 升级到 2.6 后，动态字段的 Collection 出现 `the length of valid_data of field($meta) is wrong` 错误，应该怎么处理？

**答案**：这是 Milvus 2.5 到 2.6 的动态字段兼容性问题。解决方案是升级到 Milvus Server 2.6.13 或更高版本，该版本修复了动态字段在升级后的 insert/upsert 异常。同时建议升级 pymilvus SDK 到对应版本，保持客户端和服务端版本对齐。来源：GitHub Issue #48637。

---

## 第29章：2026 年选型建议与技术趋势

### 29.1 选型决策树

```
你有 PostgreSQL 吗？
├─ 是 → 数据量 < 1000万？
│      ├─ 是 → pgvector（先试试，不够再换）
│      └─ 否 → 专用向量数据库
└─ 否 → 专用向量数据库

专用向量数据库选哪个？
├─ 需要亿级规模 / K8s 环境 → Milvus
├─ 需要最快延迟 / 复杂过滤 → Qdrant
├─ 需要混合搜索 / 知识图谱 → Weaviate
├─ 零运维团队 / 预算充足 → Pinecone
└─ 欧盟合规 / 数据驻留 → Qdrant 或 Weaviate 自托管
```

### 29.2 2026 年技术趋势

**趋势一：稀疏向量（Sparse Vector）成为标配**
- Milvus 2.5+ 原生支持 SPARSE_FLOAT_VECTOR
- BM25 + Dense Vector 的混合搜索成为 RAG 最佳实践

**趋势二：量化技术降低成本**
- IVF_SQ8 可以把内存成本降低 70%
- BFLOAT16_VECTOR 在精度损失极小的情况下省 50% 内存
- 十亿级向量从"不可能"变成"可行"

**趋势三：过滤搜索成为性能分水岭**
- 2026 年研究表明：无过滤的 ANN benchmark 不能反映生产性能
- 带 metadata filter 的查询，IVF_FLAT 可能比 HNSW 更快
- 选型时必须测试带过滤的场景

**趋势四：Woodpecker WAL 简化运维**
- Milvus 2.6 引入 Woodpecker，零磁盘 WAL
- 不再需要维护 Pulsar/Kafka，降低运维复杂度

### 29.3 Milvus 的优势与劣势

**优势：**
- 开源、云原生、水平扩展
- 亿级向量标准方案
- 丰富的索引类型（CPU + GPU）
- 活跃的社区（GitHub 30k+ stars）

**劣势：**
- 运维复杂（etcd + MinIO + Proxy + Coordinator + Worker）
- 学习曲线陡峭
- 单节点部署过重

### 29.4 何时选 Milvus

| 情况 | 建议 |
|---|---|
| 向量数据 > 1 亿 | 强烈建议 Milvus |
| 已在用 Kubernetes | Milvus 是最佳选择 |
| 需要 GPU 加速 | Milvus 原生支持 |
| 需要多租户 + 细粒度权限 | Milvus RBAC 完善 |
| 向量数据 < 100 万 | 过度设计，用 pgvector 或 Chroma |
| 无运维团队 | 考虑 Zilliz Cloud（Milvus 托管版） |

### 本章测试题

**题目 30**：2026 年向量数据库的四大技术趋势是什么？为什么说"无过滤的 ANN benchmark 不能反映生产性能"？

**答案**：四大趋势：1）稀疏向量（Sparse Vector）成为 RAG 标配，BM25 + Dense Vector 混合搜索成熟；2）量化技术（IVF_SQ8、BFLOAT16）大幅降低内存成本，使十亿级向量可行；3）过滤搜索成为性能分水岭，带 metadata filter 的查询在生产中比裸 ANN 更常见；4）Woodpecker WAL 简化运维，不再需要维护 Pulsar/Kafka。无过滤的 ANN benchmark 不能反映生产性能，因为真实 RAG 查询几乎都带有 metadata filter（如按部门、日期、权限过滤），而过滤会显著改变不同索引的相对性能（如低选择性过滤时 IVF_FLAT 可能比 HNSW 更快）。

---

## 第30章：总结与速查卡

### 30.1 核心速查卡

| 主题 | 推荐选择 |
|---|---|
| 连接方式 | `MilvusClient(uri="...", timeout=60)` |
| 生产索引 | `HNSW`，`metric_type="COSINE"` |
| 内存受限 | `IVF_SQ8` 或 `IVF_PQ` |
| 文本搜索 Metric | `COSINE` |
| 一致性级别 | `Bounded Staleness` |
| 标量过滤索引 | `INVERTED` |
| 超时设置 | ≥30 秒 |

### 30.2 关键不可变项

创建 Collection 后，以下项**不可更改**：
- 向量维度（dim）
- Metric Type
- 字段的 DataType

改这些必须**删了重建**。

### 30.3 官方资源

- 架构文档：https://milvus.io/docs/architecture_overview.md
- Python SDK：https://milvus.io/docs/python_sdk.md
- Release Notes：https://milvus.io/docs/release_notes.md
- GitHub：https://github.com/milvus-io/milvus

---

---

## 第31章：本项目实战——KnowledgeVectorStore 架构与连接设计

### 31.1 为什么看项目代码比看官方文档更重要

官方文档教你怎么用 Milvus，但不会告诉你：
- 连接失败时服务应该直接崩溃还是优雅降级？
- 一个 chunk 该多大才能让 RAG 回答质量最优？
- ACL 过滤在向量服务端做还是在应用层做？

这些问题的答案藏在工程代码里。这一章结合本项目的 `KnowledgeVectorStore`（`backend/app/vectorstore/milvus_client.py`），讲清楚一个真实的生产系统是怎么封装 Milvus 的。

### 31.2 架构总览：三副本容错设计

本项目的 `KnowledgeVectorStore` 同时维护了三份数据：

| 副本 | 存储位置 | 作用 | 失效场景 |
|---|---|---|---|
| **内存副本** | `self._records`（Python list） | 支撑 sparse 检索和本地回退 | 进程重启即丢失 |
| **本地文件副本** | `local_index.json` | 进程重启后恢复内存索引 | 文件被删即丢失 |
| **Milvus 向量副本** | Milvus Collection | dense 主路径的 ANN 检索 | Milvus 服务宕机 |

**为什么需要三副本？**
- 内存副本：sparse 检索和本地回退需要遍历全部 chunk，内存遍历最快
- 本地文件副本：进程重启后从文件恢复，避免每次启动都重建索引
- Milvus 向量副本：真正的向量检索能力，支持语义相似度搜索

**关键设计：Milvus 失效时不阻塞写入**

```python
def _try_build_milvus_index(self, documents: list[Document]) -> None:
    try:
        self._milvus = Milvus(
            embedding_function=embeddings,
            collection_name=self._settings.milvus_collection_name,
            connection_args={...},
            index_params={...},
            ...
        )
        self._milvus.add_documents(documents)
    except Exception:
        self._milvus = None  # ← 连接失败就置空，不抛异常
```

这意味着：即使 Milvus 连接不上，文档写入流程仍然继续——内存和本地文件两份数据已经落盘，Milvus 恢复后可以重建向量索引。这是生产系统的**容错设计**，不是 demo 能写出来的。

### 31.3 连接方式：为什么用 langchain_milvus 而非原生 pymilvus

本项目没有直接使用 `pymilvus.MilvusClient`，而是用了 `langchain_milvus.Milvus`。为什么？

| 维度 | 原生 pymilvus | langchain_milvus |
|---|---|---|
| Schema 管理 | 手动定义 FieldSchema、DataType | 自动从 Document 对象推导 |
| 嵌入调用 | 手动调 Embedding Model 生成向量 | 自动调用 embedding_function |
| 接口风格 | 面向 Milvus 原生 API | 面向 LangChain 统一接口 |
| 灵活性 | 极高，所有参数可控 | 中等，封装了常见模式 |

**本项目的考量：**
1. **快速落地**：LangChain 封装自动处理了 Schema 创建、向量生成、批量插入，减少重复代码
2. **生态兼容**：`Milvus` 类实现了 LangChain 的 `VectorStore` 接口，可以无缝替换为 Qdrant、Pinecone 等
3. **够用原则**：当前场景不需要手动调优 HNSW 的每个参数，封装层提供的默认值已满足需求

**但代价是：**
- 看不到底层的 `FieldSchema` 定义
- 无法直接控制 `dim`、`metric_type` 等参数的验证
- 索引参数写死在代码里，不便于运行时动态调整

### 31.4 连接配置解析

```python
# backend/app/core/config.py
milvus_host: str = "localhost"
milvus_port: int = 19530
milvus_user: str = ""
milvus_password: str = ""
milvus_secure: bool = False
milvus_collection_name: str = "enterprise_knowledge"
```

**配置决策：**
- `host=localhost`：开发和单机部署的默认值，生产环境应改为内网 IP 或 K8s Service 名
- `port=19530`：Milvus 默认 gRPC 端口
- `secure=False`：开发环境关闭 TLS，生产环境必须开启
- `collection_name="enterprise_knowledge"`：单 Collection 设计，按 `department` 字段做分区隔离

**缺失的配置项（生产应该补）：**
- `timeout`：未配置，使用 LangChain 默认值（可能偏短）
- `db_name`：未配置，使用默认 `default` 数据库
- `partition_name`：未显式指定，依赖 `partition_key_field` 自动分区

### 31.5 单例模式与生命周期

```python
@lru_cache
def get_knowledge_vectorstore() -> KnowledgeVectorStore:
    return KnowledgeVectorStore()
```

**设计意图：**
- 全应用共享同一个 `KnowledgeVectorStore` 实例
- 避免重复初始化 Milvus 连接和 Embedding Model
- `@lru_cache` 保证多次调用返回同一对象

**生命周期注意事项：**
- 进程启动后首次调用 `search()` 或 `index_documents()` 时才真正建立 Milvus 连接
- Milvus 连接是懒加载的（lazy initialization），不会阻塞应用启动
- 如果 Milvus 在运行中宕机，`self._milvus` 已非 None，下次搜索时会抛异常并进入回退路径

### 本章测试题

**题目 31**：本项目为什么同时维护内存、本地文件、Milvus 三份数据？`_try_build_milvus_index` 中的 `except Exception: self._milvus = None` 有什么工程意义？

**答案**：三副本设计是为了在不同故障场景下保证检索服务可用：内存副本支撑 sparse 检索和本地回退（最快但重启丢失）；本地文件副本用于进程重启后恢复（持久但检索慢）；Milvus 向量副本提供真正的语义检索能力（强大但依赖外部服务）。`except Exception: self._milvus = None` 是容错设计——Milvus 连接或写入失败时不抛异常，保证文档写入流程不因向量层故障而中断。后续检索会自动回退到本地词法路径，服务不崩溃。

---

## 第32章：本项目实战——索引参数与 Chunking 策略的工程权衡

### 32.1 索引参数：HNSW M=16、efConstruction=200 是怎么定的

```python
# backend/app/vectorstore/milvus_client.py
index_params={
    "metric_type": "COSINE",
    "index_type": "HNSW",
    "params": {"M": 16, "efConstruction": 200},
},
search_params={
    "metric_type": "COSINE",
    "params": {"ef": 64},
},
```

**HNSW 参数的工程含义：**

| 参数 | 取值 | 含义 | 为什么选这个值 |
|---|---|---|---|
| `M` | 16 | 每个节点最多连 16 条边 | Milvus 默认值，在"查询速度"和"内存占用"之间的平衡。M=8 内存更少但搜索更慢；M=32 搜索更快但内存翻倍 |
| `efConstruction` | 200 | 建图时考察 200 个候选邻居 | 默认值，保证图质量足够高。百万级数据下建图时间可接受（约 20-60 秒） |
| `ef` | 64 | 搜索时考察 64 个候选 | `ef = limit * 2` 的经验公式。默认 top_k=5，所以 64 远大于需求，保证召回率 |

**Metric Type 选 COSINE 的原因：**
- 本项目使用 OpenAI 的 Embedding Model（`text-embedding-3-small` 或 `text-embedding-ada-002`）
- 这些模型的输出向量已经做了归一化（模长接近 1）
- COSINE 在归一化向量上等价于 IP（内积），且对向量长度不敏感
- 文本语义搜索的行业标准就是 COSINE

**为什么没有调参空间？**
- 当前代码把索引参数硬编码在 `_try_build_milvus_index` 中
- 如果后续需要支持多索引策略（如低延迟用 HNSW、低成本用 IVF_SQ8），需要把 `index_params` 抽成配置项

### 32.2 Chunking 策略：512/128 与 1024/256 的决策逻辑

```python
# backend/app/services/knowledge_ingestion_service.py
DEFAULT_CHUNK_SIZE = 512        # 默认单块最大 token 数
DEFAULT_CHUNK_OVERLAP = 128     # 相邻块重叠 token 数

OVERRIDE_DOC_TYPES = {"合同", "协议", "表格", "流程表单", "审批模板", "通知", "公告"}
```

**512/128 的默认值适用于大多数文档：**
- 512 tokens ≈ 400-500 个汉字，是一段合理的语义单元
- 128 tokens 的重叠保证上下文连续性，避免关键信息被切分在两块边界上
- 使用 `tiktoken`（`cl100k_base`）计数，对中文做了修正（中文字符按 1.5 倍加权）

**为什么某些文档类型需要 1024/256？**

| 文档类型 | 为什么需要更大的 chunk | 示例 |
|---|---|---|
| 合同 | 条款之间有依赖关系，切太碎会丢失"第 X 条引用第 Y 条"的上下文 | "如乙方违反第 3.2 条，则按第 5.1 条处理" |
| 协议 | 同合同，条款级语义单元较长 | 保密协议中的责任界定段落 |
| 表格 | 表头 + 多行数据需要一起理解 | 一张工资表只有表头+几行，512 足够，但复杂报表需要更大 |
| 流程表单 | 表单字段之间有逻辑依赖 | "如果选了 A，则 B 字段必填" |
| 审批模板 | 审批节点和条件需要完整上下文 | "部门经理审批 → 财务审批 → 总经理审批" |
| 通知/公告 | 通常是完整短文，不需要切分 | 一篇 800 字的通知，切成两块反而破坏阅读体验 |

**工程权衡：**
- chunk 越大，单块信息越完整，RAG 回答质量越高
- chunk 越大，每块向量占用的内存越多，Milvus 搜索时需要加载的数据量越大
- chunk 越大，总 chunk 数量越少，检索时的候选集越稀疏

当前设计是**平衡策略**：默认 512 保证大多数场景可用，特殊文档类型放宽到 1024。

### 32.3 分区策略：按 department 做 partition_key

```python
Milvus(
    ...
    partition_key_field="department",
    num_partitions=4,
)
```

**为什么按 department 分区？**
- 本项目 ACL 的核心维度是"部门可见性"
- 同一个部门的查询只会命中该部门的 partition，减少搜索数据量
- Milvus 的 partition pruning 在服务端自动完成，不需要应用层干预

**num_partitions=4 的考虑：**
- 当前部门数量较少（HR、Finance、Tech 等）
- 4 个分区足够覆盖现有部门，未来部门增加时可以调大
- 分区数不是越多越好，每个分区都有管理开销

### 本章测试题

**题目 32**：本项目为什么选 HNSW 而非 IVF_PQ？如果未来数据量从 100 万涨到 1 亿，索引策略应该怎么调整？

**答案**：当前选 HNSW 是因为数据量在百万级以下，HNSW 的查询速度（QPS ~1885）和召回率（~94%）是最优的，内存开销（3.24 GB）在可接受范围内。如果数据量涨到 1 亿，HNSW 的内存占用会达到约 450-600 GB，成本过高。此时应该评估切换到 IVF_SQ8（内存降至约 75-100 GB，召回率仅降 2-3%）或 IVF_PQ（内存降至约 30-60 GB，召回率降 7-10%）。如果预算允许，也可以增加 QueryNode 机器来分摊 HNSW 的内存压力。关键原则：一次只改一个变量，改后跑 benchmark 验证。

---

## 第33章：重难点——ACL 过滤在三套链路中的一致性

### 33.1 这是安全红线，不是性能优化

本项目的 `KnowledgeVectorStore.search()` 有三条检索路径：
1. **dense 主路径**：`Milvus.max_marginal_relevance_search(expr=...)`
2. **sparse 补充路径**：`_sparse_search(keywords=...)`
3. **本地回退路径**：`_lexical_search()`（Milvus 不可用时）

**核心安全约束：三条路径必须复用同一套 ACL 逻辑。**

如果 Milvus 正常时用户只能看到 A 文档，但 Milvus 宕机后回退到本地检索时用户突然能看到 B 文档——这就是**权限漏洞**。

### 33.2 dense 路径的 ACL 实现：Milvus expr

```python
def _build_milvus_filter(self, access_policy, *, history_lookup):
    if access_policy is not None and access_policy.milvus_filter:
        base = access_policy.milvus_filter
    else:
        parts = [f'status == "active"', "is_latest == true"]
        base = " and ".join(parts)

    if history_lookup:
        # 放宽 is_latest 限制，允许命中历史版本
        base = base.replace("is_latest == true",
                            "is_latest == true or is_latest == false")
    return base
```

**expr 表达式最终长什么样？**

```
status == "active" and is_latest == true
    and (
        visibility_scope == "public"
        or (visibility_scope == "department" and department in ["HR"])
        or (visibility_scope == "project" and project_ids in ["proj_001"])
        or (visibility_scope == "private" and owner_user_id == "user_123")
    )
```

这个表达式由 `AccessPolicyResolver`（`backend/app/services/access_policy_service.py`）统一生成，包含：
- `status` 过滤：默认只搜 active 文档
- `is_latest` 过滤：默认只搜最新版本
- `visibility_scope` 分级：public / department / project / private

### 33.3 本地回退路径的 ACL 实现：_document_passes_acl

```python
def _document_passes_acl(self, metadata, access_policy, *, history_lookup):
    # 1. 状态过滤
    status = metadata.get("status", "active")
    if status not in {"active", "sync_pending"}:
        if not history_lookup:
            return False

    # 2. 版本过滤
    if not history_lookup and not metadata.get("is_latest", True):
        return False

    # 3. visibility_scope 分级过滤
    if access_policy is None:
        return True

    scope = metadata.get("visibility_scope", "public")
    if scope == "public":
        return True
    if scope == "department":
        return metadata.get("department") in access_policy.allowed_departments
    if scope == "project":
        doc_projects = set(metadata.get("project_ids", []))
        return bool(doc_projects & set(access_policy.allowed_project_ids))
    if scope == "private":
        if metadata.get("doc_id") in access_policy.can_read_private_doc_ids:
            return True
        return metadata.get("owner_user_id") == access_policy.user_id
```

### 33.4 为什么必须一致？不一致的后果是什么

**一致性的要求：** `_document_passes_acl` 的返回值必须与 `_build_milvus_filter` 的 expr 语义完全等价。

**不一致的典型场景：**

| 场景 | Milvus expr（dense 路径） | 本地过滤（回退路径） | 后果 |
|---|---|---|---|
| A | 过滤了 deprecated 文档 | 忘了过滤 deprecated | Milvus 宕机后用户看到已作废文档 |
| B | is_latest 为 False 不可见 | is_latest 没检查 | 用户看到过期版本，内容可能已失效 |
| C | project scope 要求交集 | project scope 要求包含 | 部分 project 文档可见性不一致 |

**本项目的保障措施：**
1. `search()` 方法的签名统一接收 `access_policy` 参数，三条路径都从同一个对象读取权限
2. `_build_milvus_filter` 和 `_document_passes_acl` 的判断顺序一致：先 status，再 is_latest，再 visibility_scope
3. 单元测试中覆盖了 ACL 一致性校验（`test_milvus_client.py`）

### 33.5 history_lookup 的特殊处理

```python
# dense 路径
if history_lookup:
    base = base.replace("is_latest == true",
                        "is_latest == true or is_latest == false")

# 本地回退路径
if not history_lookup and not metadata.get("is_latest", True):
    return False
```

**为什么 history_lookup 需要两套实现？**
- dense 路径是**字符串替换**：修改 expr 表达式
- 本地回退路径是**条件跳过**：直接绕过 is_latest 检查

**风险点：** 如果有人在 `_build_milvus_filter` 中改了替换逻辑，但忘了同步改 `_document_passes_acl`，就会出现 history_lookup 模式下两套路径行为不一致。

### ⚠️ 本章重难点

- **重点**：三条检索路径（dense/sparse/本地回退）必须复用同一套 ACL 逻辑。`_build_milvus_filter` 生成 Milvus expr，`_document_passes_acl` 做本地过滤，两者语义必须完全一致。
- **难点**：history_lookup 模式下两套实现的同步问题——dense 路径用字符串替换修改 expr，本地路径用条件跳过绕过检查。修改其中一方时必须同步修改另一方，否则会出现 history_lookup 模式下两套路径行为不一致的漏洞。

### 本章测试题

**题目 33**：为什么 `_document_passes_acl` 必须与 `_build_milvus_filter` 的 expr 语义完全一致？如果 Milvus 正常时用户看不到某文档，但 Milvus 宕机后回退到本地检索时用户能看到，这意味着什么？

**答案**：这是一个安全漏洞（权限窗口）。`_build_milvus_filter` 在 Milvus 服务端过滤候选文档，`_document_passes_acl` 在本地回退路径过滤候选文档。如果两者语义不一致，Milvus 可用和不可用时同一用户会看到不同的文档集合。这意味着攻击者可以通过制造 Milvus 故障（如网络攻击、资源耗尽）来绕过权限控制，访问本不该看到的文档。本项目的安全设计原则是：dense 路径、sparse 路径、本地回退路径必须复用同一套 ACL 逻辑，不允许各写一套过滤规则。

---

## 第34章：重难点——混合检索的 RRF 融合与 Rerank 调优

### 34.1 为什么需要三路检索

本项目 `KnowledgeVectorStore.search()` 实现了三路检索：

| 路径 | 技术 | 召回什么 | 弥补 dense 的什么缺陷 |
|---|---|---|---|
| **dense** | HNSW + COSINE（Milvus） | 语义相似的 chunk | — |
| **sparse** | keywords 命中评分（本地） | 包含关键词的 chunk | dense 对罕见词/专有名词召回不足 |
| **本地回退** | token 重叠 + MMR（本地） | 词法匹配的 chunk | Milvus 不可用时兜底 |

**dense 的盲区：**
- 用户问"2024 年 Q3 财报中净利润是多少"，dense 可能召回"2023 年 Q4 财报"（语义相似但时间错误）
- sparse 路径通过关键词 "2024"、"Q3"、"净利润" 可以精确定位目标文档

**sparse 的盲区：**
- 用户问"人工智能的发展趋势"，关键词可能只命中标题， miss 掉正文中语义相关但未出现关键词的段落
- dense 路径通过语义向量可以召回这些段落

### 34.2 RRF 融合公式与参数

```python
def _rrf_merge(self, *result_lists, rank_constant=60):
    scores = {}
    docs_by_id = {}

    for results in result_lists:
        for rank, item in enumerate(results, start=1):
            cid = item.get("chunk_id", "")
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (rank_constant + rank)
            docs_by_id[cid] = item

    sorted_ids = sorted(scores, key=scores.get, reverse=True)
    return [docs_by_id[cid] for cid in sorted_ids]
```

**公式：** `score = Σ(1 / (rank_constant + rank))`

**rank_constant=60 的含义：**
- 排名差异对最终得分的影响被"平滑"了
- 第一名（rank=1）得分：1/61 ≈ 0.0164
- 第十名（rank=10）得分：1/70 ≈ 0.0143
- 差异很小，意味着**不迷信任何一路的排名**，给多路结果公平的融合机会

**为什么不用简单加权平均？**
- dense 和 sparse 的得分尺度不同（一个是余弦相似度 0-1，一个是关键词命中比例 0-1）
- 直接加权会导致某一路因得分偏高而主导结果
- RRF 只依赖排名，不依赖原始得分，天然消除尺度差异

### 34.3 bias_mode：控制 dense 与 sparse 的权重

```python
if bias_mode == "semantic_bias":
    dense_top_k = int(top_k * 1.5)
    sparse_top_k = max(1, int(top_k * 0.5))
elif bias_mode == "keyword_bias":
    dense_top_k = max(1, int(top_k * 0.5))
    sparse_top_k = int(top_k * 1.5)
```

| 模式 | dense 候选数 | sparse 候选数 | 适用场景 |
|---|---|---|---|
| **balanced**（默认） | top_k | top_k | 通用场景 |
| **semantic_bias** | 1.5×top_k | 0.5×top_k | 用户问的是概念、原理、趋势 |
| **keyword_bias** | 0.5×top_k | 1.5×top_k | 用户问的是具体数据、编号、人名 |

**设计意图：**
- bias_mode 不是修改 RRF 公式，而是**在融合前调整各路输入的规模**
- semantic_bias 时给 dense 更多候选，因为语义搜索更适合回答开放性问题
- keyword_bias 时给 sparse 更多候选，因为关键词匹配更适合回答精确问题

### 34.4 Rerank 精排：为什么 RRF 之后还需要一次排序

```python
merged = self._rrf_merge(dense_results, sparse_results,
                         rank_constant=self._settings.knowledge_rrf_rank_constant)
reranked = self._rerank_service.rerank(query, merged, top_k=top_k, profile=effective_profile)
```

**RRF 的问题：**
- RRF 只考虑排名，不考虑查询与文档的实际语义相关性
- 两个文档在各自路径中排名相同，RRF 会给它们同样的融合得分
- 但其中一个可能与查询更相关

**Rerank 的作用：**
- 用一个轻量级的交叉编码器（Cross-Encoder）或语义模型，重新计算"查询-文档"的相关性得分
- 这个得分比 RRF 的间接排名更准确
- 最终输出 Top-K 给 LLM 生成阶段

**本项目的 Rerank 配置：**

```python
# backend/app/core/config.py
knowledge_rerank_top_k: int = 5           # rerank 后最终返回 5 条
knowledge_rerank_input_max: int = 50      # 标准档位输入 50 条候选
knowledge_rerank_input_high_recall_max: int = 80  # 高召回档位输入 80 条候选
```

### 34.5 重难点总结：调优时的依赖链

混合检索的调优不是调一个参数，而是调一条**依赖链**：

```
chunk_size ──→ 影响单块信息密度 ──→ 影响 Embedding 质量 ──→ 影响 dense 召回
top_k ──→ 决定候选规模 ──→ 影响 dense/sparse 的输入规模 ──→ 影响 RRF 融合质量
bias_mode ──→ 调整 dense/sparse 比例 ──→ 影响 RRF 各路输入权重
rank_constant ──→ 控制 RRF 平滑度 ──→ 影响多路融合公平性
rerank_input_max ──→ 控制 rerank 的输入规模 ──→ 影响最终排序精度
```

**调优原则：** 一次只动一个参数，用真实查询集跑 A/B 测试，观察召回率和回答质量。

### ⚠️ 本章重难点

- **重点**：RRF 融合用排名而非原始得分，天然消除 dense（余弦相似度）和 sparse（关键词命中比例）的尺度差异。rank_constant=60 使排名差异的影响平滑。
- **难点**：调优是一条依赖链——chunk_size 影响 Embedding 质量，top_k 影响候选规模，bias_mode 调整 dense/sparse 比例，rerank_input_max 影响最终排序精度。一次只动一个参数，改后跑 A/B 测试。

### 本章测试题

**题目 34**：RRF 融合为什么用 `rank_constant=60` 而不是简单对 dense 和 sparse 的原始得分取平均？bias_mode 的设计意图是什么？

**答案**：RRF 用排名而非原始得分，是因为 dense 路径（余弦相似度，范围 0-1）和 sparse 路径（关键词命中比例，范围 0-1）的得分尺度虽然数值范围相同，但分布特征不同——dense 的 top 结果得分通常非常接近（如 0.92 vs 0.91），而 sparse 的得分离散度更大。直接加权平均会导致某一路因得分分布特征而主导结果。RRF 通过 `1/(rank_constant + rank)` 只依赖排名位置，天然消除尺度差异；rank_constant=60 使排名差异对最终得分的影响较小，给多路结果公平的融合机会。bias_mode 的设计意图是在 RRF 融合前调整各路输入的候选规模：semantic_bias 扩大 dense 候选数（适合概念性问题），keyword_bias 扩大 sparse 候选数（适合精确数据查询），balanced 保持平衡。

---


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

> 本文档完。如有疑问，参考官方文档：https://milvus.io/docs
