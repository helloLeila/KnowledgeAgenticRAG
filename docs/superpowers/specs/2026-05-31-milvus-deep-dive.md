# Milvus 深度指南：从入门到生产

> 本文档面向：正在使用或准备使用 Milvus 的开发者、架构师、运维工程师。
> 要求：看完能给别人讲清楚 Milvus 是什么、怎么用、坑在哪、什么时候选它。

---

## 第1章：封面与导读

### 1.1 本文档讲什么

本文档是一份 Milvus（米维思）向量数据库的深度技术指南，共 30 章，覆盖以下主题：

| 章节 | 内容 | 难度 |
|---|---|---|
| 1-3 | Milvus 是什么、为什么需要向量数据库 | 入门 |
| 4-5 | 技术选型与整体架构 | 入门 |
| 6-9 | 四大核心组件逐层拆解 | 进阶 |
| 10-11 | 数据写入与查询的完整链路 | 进阶 |
| 12-15 | Python SDK（pymilvus）连接与 Schema | 实操 |
| 16-20 | 索引类型、Metric Types、搜索参数 | 核心 |
| 21-24 | 过滤、一致性、权限控制 | 进阶 |
| 25 | Attu 可视化工具 | 实操 |
| 26-28 | 生产踩坑实录 | 必读 |
| 29-30 | 2026 选型建议与测试题 | 总结 |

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

