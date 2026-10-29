# DeepSeek 切换与项目现状核查

核查日期：2026-10-18。结论依据为当前工作区代码、配置字段、测试及只读最小复现。未提交的既有修改已保留。

## 一. 结论与关键问题

| 项目 | 结论 | 置信度 |
| --- | --- | --- |
| DeepSeek | 已实现独立供应商路由，主模型与辅助模型默认 deepseek-flash；本地已设置 LLM_PROVIDER=deepseek。用户待填 Key，尚未验证真实 API | 高；真实调用结果未知 |
| 多 agent | 已有单个 LangGraph 的多节点业务编排；没有独立专家 agent 的任务委派、并行汇总与协作状态 | 高 |
| RAG | 新旧实现并存，有向量检索、关键词匹配、融合与引用代码；生产入口尚有关键接线断点 | 高 |
| Milvus | 当前 Docker daemon 不可连接，无法验证服务及集合；代码已有兼容补丁，尚缺端到端证据 | 高；历史运行结果未知 |

### （一） 必须解决：P0

1. **身份字段不一致。** 主图 `GraphState`/聊天服务使用 `current_user`，`knowledge_rag_node` 读取 `user`。最小复现中，传入 `current_user` 后，下游收到的 user 是 None。接通知识数据后，部门和私有文档过滤会缺失。
2. **dense 与本地 ACL 不等价。** `resolve_access_policy()` 在缺少 private 授权列表时加入 `visibility_scope != "private"` 的 OR 分支，可能放开其他部门/project 文档；历史过滤直接替换成未加括号的 OR 表达式，存在条件优先级问题。应在接通真实知识检索前修复并测试。

### （二） 应该解决：P1

| 缺口 | 证据与影响 | 验收标准 |
| --- | --- | --- |
| 检索实例未连接 | `run_retrieval_pipeline()` 默认 `KnowledgeVectorStore()`；新实例 records=0、milvus=None，未复用启动时建索引的单例 | 上传文档后，在真实聊天与 /knowledge/search 均能召回同一 chunk |
| 新 ingestion 未接通 | 上传路由调用旧 KnowledgeService；新 KnowledgeIngestionService 初始化没有创建 `_parser` | 新接入、解析失败重试、索引失败重试测试全部通过 |
| 分块与元数据不统一 | 现有上传路径使用 800 字符/150 overlap；新服务才定义 512 tokens/128 overlap；旧 chunk 缺失新字段 | 明确唯一上传路径，所有 chunk 具有稳定 chunk_id、ACL、版本和状态字段 |
| Milvus schema 与过滤字段不一致 | 初始化指定 metadata JSON；过滤表达式却引用顶层 status/is_latest/visibility_scope 等；同步脚本同样只写 metadata JSON | 实测过滤与字段位置一致，包含权限、历史、过期数据用例 |
| 索引生命周期不完整 | rebuild 将全量文档再次 add，drop_old=False；删除文档未见对应的 Milvus 实体删除 | 重建不重复，删除和改权限后 dense 检索立即遵循新状态 |
| 召回与排序需补齐 | sparse 是关键词命中率；rerank 使用原 score，能覆盖 RRF 排序；不是模型相关性重排 | 接入 BM25/重排模型，使用带标注问题集评估 Recall@K/MRR |
| 低召回恢复逻辑无效 | rewrite retry 仍执行同样规则；upscale 标记在 search 开头被重置；HyDE 只设标记 | 每个 fallback 动作实际改变检索，且 trace 如实记录 |
| 审计/调试未接入闭环 | 审计与调试服务有定义；实际 pipeline 只填写部分 trace，未调用审计服务 | 实际请求可查各路候选、融合、重排、拒绝原因和审计记录 |

### （三） 可以后续推进：P2

- 独立专家 agent、Supervisor 委派、跨领域并行任务、汇总与失败恢复。
- 将 InMemorySaver 替换为持久化 checkpoint；Redis 当前主要是配置和基础设施预留。
- Citation 的 version、真实页码、完整内容传递与前端原文定位。
- 完整语义可信度检查：现有 hallucination_check 主要检查是否有来源/结构化结果。
- 真实商旅供应商接口：本地配置的地址为空，目前使用本地订单回退。
- 前端代码分包：构建通过，但主 JS 压缩后约 1.59 MB，存在体积告警。

## 二. DeepSeek 已完成的改动

- `backend/.env`：切换供应商并加入 DEEPSEEK_* 字段，真实 Key 留空供用户填写。
- `backend/app/core/config.py`：独立的 DeepSeek Key、地址、主模型与辅助模型；缺 Key 时 llm_enabled=False。
- `backend/app/core/llm.py`：两类聊天工厂均接入 DeepSeek，显式关闭思考；Embedding 工厂保留既有实现。
- `backend/tests/test_llm.py`：增加 8 项路由、空 Key、辅助模型与凭据隔离检查。
- `backend/tests/conftest.py`：隔离 DEEPSEEK_* 环境变量，避免真实凭据污染测试。
- `backend/.env.example`、`README.md`、`Makefile`：更新示例、使用说明与开发启动地址。

用户填写 `backend/.env` 中的 `DEEPSEEK_API_KEY` 后，重启后端：`make dev-backend`。
既有 OPENAI_* 仍服务于 DashScope 的 text-embedding-v3，不应替换为 DeepSeek Key。
此次聊天供应商切换本身不改变向量模型，也不要求重建向量。

官方依据：[首次调用 API](https://api-docs.deepseek.com/zh-cn/)、[思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/)。

## 三. 多 agent 的实际体现

`backend/app/agents/office_assistant_graph.py` 编译一个 StateGraph，包含 11 个节点，使用 InMemorySaver。

- 共享状态中完成意图路由、权限检查、知识检索、相关性评估、联网补充、薪酬/个人信息/商旅业务、写作规划、正文生成及可信度检查。
- 前端通过 SSE status 显示节点进度，通过 sources 显示引用。这些步骤可视化反映业务执行过程。
- 当前没有独立专家的目标/状态/工具循环、Supervisor 动态委派、并行分支汇合或专家交接协议。按工程实质应称为多节点工作流。
- 主/utility 模型分层已用于分类、抽取和评分；planner 仍使用主模型。多个模型调用本身不足以构成多个自主 agent。

## 四. RAG 检索技术

| 阶段 | 当前代码 |
| --- | --- |
| 文档解析 | LangChain UnstructuredFileLoader；新服务 DocumentParser 存在但接入不完整 |
| 分块 | 实际旧上传：RecursiveCharacterTextSplitter，800 字符/150 overlap；新方案：tiktoken，512/128 |
| Embedding | 本地配置 DashScope text-embedding-v3，工厂使用 DashScopeEmbeddings |
| dense | langchain-milvus + pymilvus；HNSW，COSINE，M=16，efConstruction=200，ef=64；检索调用 MMR |
| sparse | 遍历本地 records，按命中关键词数/关键词数评分；没有 BM25 的 IDF、TF 与长度归一化 |
| 本地回退 | 中文单字/英文词 token 重叠分数，Jaccard 多样性惩罚，MMR λ=0.65 |
| 融合 | RRF，rank_constant=60；用 chunk_id 去重 |
| 重排 | 对旧 score 降序排序；query 未参与新的相关性计算，未接 cross-encoder |
| 改写 | 规则清洗、替换、正则关键词；非 LLM 改写；HyDE 扩写未实现 |
| 引用 | doc_id/chunk_id/source_file/section_path/snippet；version 留空，旧节点映射页码为 1、分数为 0 |

这些描述区分代码实现与运行接通状态。当前不能用“Milvus + BM25 + 模型 reranker 已经完整上线”描述本项目。

## 五. Milvus 差在哪

1. **运行环境：** `docker compose ps --format json` 返回无法连接本机 Docker daemon；本次未启动 Docker、重建集合或同步数据，无法确认服务与数据状态。
2. **依赖兼容：** 既有未提交代码已经增加 ORM 连接 alias，并移除 partition_key_field/num_partitions，处理当前 langchain-milvus 与 Milvus 2.6 的建集合兼容问题；真实服务验证仍待完成。
3. **数据模型：** JSON metadata 与标量过滤路径不匹配，旧 ingestion 缺新 chunk 元数据；仅连通端口不足以通过检索验收。
4. **应用接线：** 检索流水线新建空 store、身份字段未传递，都会阻断真实场景。
5. **数据维护：** 全量重建、删除、权限更新的 Milvus 同步需完善。同步脚本包含 drop_collection，不宜直接作为日常增量任务。
6. **验收缺失：** 需要实测 embedding → 写入 → 带 ACL dense 检索 → 引用回答，确认没有静默回退。当前 dense 异常使用 except/pass，容易把服务故障隐藏为本地检索。

建议顺序：权限与 store 接线 → ingestion 与 schema 统一 → Milvus 端到端 → 排序与评估 → 多 agent 扩展。

## 六. 验证结果与边界

- 相关 LLM/Settings/Config 检查：18 项通过（包含新增 8 项）。
- 常规 `make test-backend`：修改前后均有相同 7 个失败，涉及知识列表、5 项 ingestion、1 项大理天气。
- 临时数据目录隔离运行后端全量：243 passed，6 failed。知识列表失败与本地已有元数据缺 filename 相关，在干净数据中未复现；其余 6 项仍失败。
- ingestion 根因：`KnowledgeIngestionService.__init__` 缺少 `_parser` 初始化。
- 大理天气：测试搜索结果固定为 2026-05-18，在当前日期运行无法通过最新天气检查；需将时间与测试数据同步隔离。
- 前端：4 tests passed；`npm run build` 成功，有 bundle 体积告警。
- `git diff --check` 通过。
- 只读最小复现确认身份字段、空 store、升档重置及 RRF 被重排覆盖；ACL 字段/表达式问题有静态证据，尚未在真实 Milvus 上验证。
- 常规测试产生的 2 个上传文件已清理，原先干净的 knowledge_metadata.json 已恢复；由测试覆盖的派生本地索引已从原始 4 份文档重新生成。业务文档源文件保留。
- DeepSeek 真实 API：未运行，等待用户填入 Key。当前模型工厂明确返回本地回退，不会继续调用 MiniMax。
