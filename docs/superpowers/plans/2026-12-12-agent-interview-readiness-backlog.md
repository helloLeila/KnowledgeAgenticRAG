# 企业 Agent 开源项目成熟度与生产化待办

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把现有企业智能办公助手从早期 MVP 推进为权限边界清晰、质量可复现、运行可恢复、部署可验证的开源 Agent 项目。

**Architecture:** 保留 Vue 3、FastAPI、LangGraph、PostgreSQL、Milvus 的现有主干，先建立干净测试与评测基线，再收敛文档接入和 ACL，接入可比较的混合检索与答案评测，之后补持久化 Agent、账号会话、运行观测和部署恢复。数据规模、检索效果和生产能力均以实测结果验收；目标值不作为已完成成果。

**Tech Stack:** Python、FastAPI、Vue 3、LangGraph、LangChain、Pydantic、PostgreSQL、Alembic、Milvus、BM25、RRF、reranker、pytest、Locust 或 k6、LangSmith（脱敏后可选）。

---

## 0. 本文使用方式与项目现状

### 当前定位

- 当前定位：**有业务闭环雏形的早期 MVP**；尚未达到生产级企业 Agent 平台的验收标准。
- 已有代码包含 FastAPI、Vue、LangGraph、多节点业务流程、知识上传/检索接口、Milvus 接入代码、SSE、演示账号和部分 ACL。
- 最近一轮工作区变更补了数据库启动不重置业务数据、RAG 用户身份传递、部分知识库 ACL、未知范围拒绝、LangSmith 环境变量同步及 ingestion parser 初始化；这些改动仍须在合并后的干净工作区复核。
- 最近一次本地验证（2026-12-14）：后端 **263 passed**、前端 **5 passed**、派发实验 **24 passed**。这仅代表对应本地测试通过，不代表云端凭据读取、ECS 容器身份或生产部署已经验证。
- 用户工作区包含已有暂存和未暂存变更及业务数据文件。后续实施必须先识别文件归属，不能重置、覆盖或用测试数据污染现有数据库、聊天历史、知识元数据。
- 本文所有指标均是**项目建议验收目标**，不是已测结果、行业保证或生产 SLA。每次实测应把环境、语料版本、索引版本、模型版本、参数和日期一并记录。

### 完成状态定义

- **未开始**：没有实现或验收证据。
- **进行中**：存在部分代码或局部测试，但端到端验收未通过。
- **已验收**：测试/报告具备可复现输入、明确环境和输出，且达到本条门槛。
- 除非对应条目附有验收报告或 CI 证据，否则不可将状态改为“已验收”。

## 1. 设计单元与文件职责

下列路径是计划新增或重点复核的位置；实施前先检查当前分支已有文件和用户改动，遵循实际代码结构，不为迎合清单重复造模块。

| 设计单元 | 主要文件 | 责任 |
|---|---|---|
| 测试隔离与数据安全 | `backend/tests/conftest.py`、`backend/app/core/database.py`、`backend/app/services/business_db_service.py`、`backend/tests/test_database_initialization.py` | 测试使用隔离目录/数据库；启动只连接和建结构；演示数据显式导入 |
| 账号、会话和迁移 | `backend/app/models/`、`backend/app/services/auth_service.py`、`backend/app/api/routes/auth.py`、`backend/app/core/security.py`、`backend/alembic/`、`backend/tests/test_auth_service.py` | 数据库用户、密码哈希、Refresh Session 轮换/撤销、禁用状态与 schema migration |
| 文档元数据、接入和 ACL | `backend/app/models/knowledge.py`、`backend/app/services/knowledge_service.py`、`backend/app/services/knowledge_ingestion_service.py`、`backend/app/services/access_policy_service.py`、`backend/app/api/routes/knowledge.py`、对应 `backend/tests/test_knowledge_*.py` | 唯一接入路径、版本与可见范围、上传/列表/检索/删除统一权限 |
| 检索评测数据与指标 | `backend/evaluation/`、`backend/scripts/evaluate_retrieval.py`、`backend/tests/evaluation/`、`docs/evaluation/` | 标注集格式、Recall/MRR/nDCG、引用、拒答和权限指标，生成可复现报告 |
| 混合检索与排序 | `backend/app/vectorstore/milvus_client.py`、`backend/app/services/rerank_service.py`、`backend/app/chains/rag_chain.py`、Milvus schema/index migration、对应检索测试 | Dense、BM25、RRF、真实 reranker、候选调试与降级行为 |
| 引用和证据校验 | `backend/app/models/knowledge_retrieval.py`、`backend/app/chains/rag_chain.py`、相关生成/校验节点、`frontend/src/` 引用组件 | chunk/version 来源可追溯；分数与页码来自真实元数据；回答主张有证据 |
| 持久化 Agent 与任务 | `backend/app/agents/office_assistant_graph.py`、`backend/app/core/lifespan.py`、PostgreSQL checkpointer/worker 集成、`backend/tests/test_office_assistant_graph.py` | PostgreSQL checkpoint、任务状态、重启恢复、幂等重试、SSE 状态 |
| 多 Agent 与工具治理 | `backend/app/agents/`、`backend/app/nodes/`、`backend/app/tools/`、`backend/tests/test_agent_*.py` | Supervisor/专家契约、最小权限、人工确认、超时/预算/取消 |
| Gateway 与观测 | `docker-compose.yml`、`backend/app/core/config.py`、模型工厂、日志/metrics 中间件、`backend/tests/test_llm*.py` | 独立模型 Gateway、密钥边界、用量/延迟/失败指标、脱敏 trace |
| 部署、恢复与负载 | `docker-compose*.yml`、`Dockerfile*`、部署脚本、`backend/tests/performance/`、`docs/operations/` | TLS、私网服务、health/readiness、容量测试、备份恢复和回滚 |
| 项目文档与发布材料 | `docs/`、`README.md`、`CHANGELOG.md` | 架构图、技术决策、实测报告、部署/贡献说明、版本变更记录 |

## 2. 验收目标基线

### 2.1 语料和规模

| 项目 | 阶段一验收 | 后续规模化验证目标 | 统计口径 |
|---|---:|---:|---|
| 唯一文档数 | 1,000 篇 | 10,000 篇 | 按稳定 `doc_id` 去重；分别报告有效、失败、重复和已删除 |
| Chunk 数 | 约 10,000 | 约 100,000 | 按实际入库且可检索的 chunk_id 统计，不以估算值替代 |
| 增长比例 | 同时报告平均值与 P50/P95 chunks/doc | 同左 | 说明解析器、chunk 策略、文本类型及文档版本 |
| 测试数据 | 可用合成/授权脱敏语料 | 可做压力数据 | 明确标为合成数据；不得宣称是门户真实新闻或内部文档 |

“文档数”和“chunk 数”是不同维度；导入数量、向量数、索引覆盖率必须来自运行统计。若数据授权和真实门户数据尚未到位，只能报告合成语料的 load-test 容量。

### 2.2 评测集

- 初始可运行基准：不少于 **300** 个人工审核问题；稳定发布基准目标为 **500** 个。
- 每条问题包含：问题文本、类别、期望可答/不可答、标注相关文档和 chunk、权限身份/部门、标注来源、人工复核状态。
- 覆盖：制度语义问答、专有名词、编号/精确匹配、多条件查询、无答案、过期/版本问题、部门 ACL、私有文档 ACL。
- 使用脱敏或授权样本；用户输入、薪酬、个人信息和真实内部文档不可未经授权上传到外部评测或追踪服务。
- 数据拆成开发集和留出集；调参只看开发集，最终发布指标报告留出集结果，避免把评测集调成训练集。

### 2.3 检索与回答质量

建议门槛（项目验收线，必要时经业务标注质量复审后调整）：

| 指标 | 总体目标 | 重点子集/解释 |
|---|---:|---|
| Recall@5 | `≥ 0.85` | 编号/专有名词类 `≥ 0.95`；以至少一个人工标注相关 chunk 命中为成功 |
| nDCG@10 | `≥ 0.80` | 相关性等级和排序标注规则需要固定 |
| MRR@10 | 报告基线并逐版本对比 | 反映首个相关结果出现位置；先不设未经基准支撑的绝对 SLA |
| 引用准确率 | `≥ 0.95` | 被引用 chunk 必须真实存在、属于当前权限结果且支持所绑定主张 |
| 关键结论引用覆盖率 | `≥ 0.90` | 人工或明确规则标出回答中的关键结论后计算 |
| 无答案拒答 | 单独报告准确率/误拒率 | 评测集包含不可答问题；既防止编造，也避免一律拒答 |
| 越权召回 | **0 次** | 跨部门、私有、禁用/过期权限样本单独执行；不可被平均分抵消 |

最终报告必须同时列出样本数、分组指标、置信区间或样本量限制、失败样例及评测版本。若人工相关性标注不一致，先复核标注，不把指标小数误当作准确真值。

### 2.4 负载与延迟

- 固定并记录目标测试硬件、CPU/内存、Milvus 部署方式、模型和 embedding 服务位置、网络条件、数据规模、索引配置。
- 负载基线：**10 个并发用户**，分别记录预热和稳态阶段；不能只给平均延迟。
- 目标：检索链路 p95 `< 500 ms`；端到端首 token 延迟 p95 `< 2 s`。两者分别计时，不含混。
- 额外报告端到端完整响应 p50/p95、错误率、超时率、每请求模型 token/成本、Milvus CPU/内存/磁盘与队列积压。
- 如果外部模型网络或供应商延迟导致首 token 目标不可达，应分解应用排队、检索、首个模型 token 时间，并如实标注瓶颈，不能隐藏外部等待。
- 只有在目标服务器或等价硬件上实际运行后，才能将负载结果作为项目能力陈述。

## 3. 阶段和待办

### 阶段 A：干净基线、测试隔离与数据保护（P0）

**目标：** 建立可信的开发/测试基线；测试不写入开发数据；全套失败被定位和关闭。

涉及：`backend/tests/conftest.py`、`backend/app/core/config.py`、`backend/app/core/database.py`、`backend/app/core/lifespan.py`、`backend/app/services/business_db_service.py`、`backend/tests/test_settings.py`、`backend/tests/test_database_initialization.py`。

- [ ] 盘点工作区和已暂存改动；为后续实施建立独立 worktree，保留当前所有用户数据和改动。
- [ ] 隔离测试用数据库、知识元数据、上传目录、聊天历史、Milvus 集合和 Settings 单例；测试清理仅能作用于测试临时目录。
- [ ] 确认启动只建结构、不 seed、不删除记录；将演示 seed 保持为明确指定数据库的显式命令。
- [ ] 修复天气测试缓存配置问题：测试在 monkeypatch 环境变量前后显式构造或清理 Settings 缓存，不让用例依赖机器环境。
- [ ] 增加回归：预先写入自定义业务/知识记录，执行初始化和重复启动，断言数据保留。
- [ ] 运行 `cd backend && ../.venv/bin/python -m pytest -q`，记录完整输出；不得通过 deselect 或跳过失败项宣称通过。
- [ ] 验收：完整后端测试全绿，测试不改工作区业务数据，`git diff --check` 通过。

**提交边界：** 测试隔离/数据安全；天气测试修复及全量基线。

### 阶段 B：账号、Refresh Session、权限矩阵与数据库迁移（P0）

**目标：** 将内存样例身份升级为可撤销的服务端账号与会话；统一应用权限边界。

涉及：`backend/app/services/auth_service.py`、`backend/app/core/security.py`、`backend/app/api/routes/auth.py`、`backend/app/models/`、Alembic 配置/迁移、`backend/tests/test_auth_service.py`、`backend/tests/test_knowledge_api.py`、`backend/tests/test_access_policy_service.py`。

- [ ] 与用户确认角色权限矩阵：员工、经理、HR 管理员、知识管理员能访问的业务字段、部门和文档范围；未确认的跨部门能力按拒绝处理。
- [ ] 建立数据库 User、Department/成员关系、角色、经理关系、账号启停字段及索引；密码仅存强哈希。
- [ ] 建立 Alembic 初始迁移和后续迁移流程；应用启动不执行隐式 schema 破坏性变更。
- [ ] 建立 RefreshSession：只存令牌哈希、会话/用户标识、过期与撤销时间、轮换关系；实现轮换、重放拒绝、退出撤销和用户禁用立即失效。
- [ ] 统一业务查询、文档列表/检索/下载/删除、聊天历史的服务端授权；前端隐藏按钮不作为安全控制。
- [ ] 为每个角色、部门、私有文档、未知 ACL metadata、过期/禁用账号写正反向测试；dense 与本地 lexical 回退结果必须保持同一 ACL 语义。
- [ ] 验收：权限矩阵中的未授权访问全部拒绝；Refresh 旧令牌无法复用；账号禁用后既有会话不能继续访问；迁移在空库和已有数据副本上均通过。

**提交边界：** 用户/组织迁移；Refresh Session；ACL 接线和矩阵测试。

### 阶段 C：统一知识接入和可恢复任务（P0/P1）

**目标：** 只有一个权威的文档上传、元数据、chunk、索引和删除流程；索引失败可恢复。

涉及：`backend/app/services/knowledge_service.py`、`backend/app/services/knowledge_ingestion_service.py`、`backend/app/models/knowledge.py`、`backend/app/api/routes/knowledge.py`、新增 worker/task 模块、上传及 ingestion 测试。

- [ ] 选定唯一上传与索引入口，淘汰或转接旧 `KnowledgeService` 与新 `KnowledgeIngestionService` 的重复路径。
- [ ] 统一 Document/DocumentVersion/Chunk 元数据契约：稳定 doc/chunk ID、部门/可见范围、所有者、状态、有效期、版本、真实来源页码和 checksum。
- [ ] 对同一文件重复上传实现确定的去重/新版本策略；新版本索引验证通过前继续服务旧版本。
- [ ] 把解析、embedding、Milvus 写入做成持久任务，状态包含排队、运行、重试等待、成功、失败、取消；使用幂等键、防止重复索引。
- [ ] 删除和权限收紧时先更新权威数据库访问状态，再异步清理索引；召回、引用和原文下载前二次鉴权。
- [ ] 覆盖 worker 崩溃重启、解析失败重试、Milvus 暂不可用、重复事件、删除后不得再检索等测试。
- [ ] 验收：任务在进程重启后可继续或明确失败；同一任务重放不产生重复有效 chunk；删除/ACL 收紧立即阻断用户访问。

**提交边界：** 契约/迁移；唯一接入路径；后台任务/重试；删除及版本同步。

### 阶段 D：检索黄金集与离线评测工具（P0）

**目标：** 在优化检索前先建立可复现的检索基线和发布门槛。

涉及：新增 `backend/evaluation/schema.py`、`backend/scripts/evaluate_retrieval.py`、`backend/tests/evaluation/`、`docs/evaluation/README.md`、版本化评测数据目录。

- [ ] 定义 JSONL/JSON 样本结构：问题、类别、可答性、相关 doc/chunk、权限用户、相关性等级、标注者、数据版本。
- [ ] 收集并双人抽样复核至少 300 个脱敏/授权问题；稳定验收集扩展到至少 500 个。
- [ ] 实现 Recall@K、MRR@K、nDCG@K；缺少检索结果、相关 chunk 和标注字段时报告输入错误，不静默给零分或跳过。
- [ ] 实现引用准确率、关键结论覆盖率、无答案拒答准确率/误拒率和越权召回计数评估；越权项单独列举样本。
- [ ] 将开发集和留出集分离，固定随机种子、模型/embedding 版本、Milvus 集合与检索配置。
- [ ] 生成机器可读结果与中文 Markdown 报告，包含数据集版本、总量/分类量、指标、阈值、失败样例和环境。
- [ ] 验收：同一配置重复运行产生相同检索候选与一致指标（生成模型非确定性指标说明容差）；脚本对缺字段和无相关文档样本有显式报错/分组规则。

**量化门槛：** 黄金集至少 300 起步、正式目标 500；项目基准目标见第 2 节。

**提交边界：** 标注 schema/样本校验；离线指标；报告和留出集机制。

### 阶段 E：Dense + 原生 BM25 + RRF + reranker（P1）

**目标：** 用同一黄金集证明每种检索策略的作用，而不是仅以技术名称判断质量。

涉及：`backend/app/vectorstore/milvus_client.py`、`backend/app/services/rerank_service.py`、`backend/app/chains/rag_chain.py`、Milvus schema/index migration、`backend/tests/test_milvus_client.py`、`backend/tests/test_rag_chain.py`。

- [ ] 选定并锁定兼容的 Milvus 版本、中文 analyzer 与原生 BM25/full-text 方案；用真实测试集合验证中文词、编号、混合文本。
- [ ] 设计新集合或版本化索引迁移，记录 embedding 模型和 schema 版本；先影子写入/评估，再切换，保留旧索引回滚路径。
- [ ] 实现四组可切换、可记录参数的对照：Dense-only、BM25-only、Hybrid+RRF、Hybrid+RRF+Reranker。
- [ ] 用真实 cross-encoder 或经批准的 rerank API 对 query-document pair 排序；超时/服务错误明确记录降级，不把原分数排序伪装成 rerank。
- [ ] 统一 dense、BM25、RRF、rerank 的 ACL 执行与候选去重；未知 visibility、跨部门文档和删除状态默认拒绝。
- [ ] 每组在同一留出集输出 Recall@5、MRR@10、nDCG@10、编号/专有名词切片、检索 p50/p95、错误率及成本。
- [ ] 验收：总体 `Recall@5 ≥ 0.85`、`nDCG@10 ≥ 0.80`；编号/专有名词 Recall@5 `≥ 0.95`；达不到则记录失败样例并迭代，不能用单次手工演示宣称通过。

**提交边界：** BM25 集合/迁移；混合检索/RRF；真实 reranker；对照实验报告。

### 阶段 F：引用真实性、证据校验和拒答（P1）

**目标：** 让每个引用能定位真实 chunk/版本，可信度校验针对证据而非仅检查来源列表非空。

涉及：`backend/app/models/knowledge_retrieval.py`、`backend/app/chains/rag_chain.py`、可信度节点、citation frontend 组件、`backend/tests/test_rag_chain.py`。

- [ ] 移除伪造/默认页码和零分；引用页码、标题、版本、chunk ID、分数必须来自解析和检索元数据，缺字段则标明未知。
- [ ] 每条引用绑定实际生成上下文中的 chunk 和不可变文档版本；前端点击能定位正确文档/页/段。
- [ ] 将答案拆分成可核验主张，检查引用是否支持主张；无法验证或证据冲突时降置信度、澄清或拒答。
- [ ] 评估无答案、过期版本、冲突文档、相似但错误文档的拒答和引用行为。
- [ ] 在黄金集报告引用准确率 `≥ 95%`、关键结论引用覆盖率 `≥ 90%`，并统计误拒和漏拒。
- [ ] 验收：伪造 doc/chunk ID、越权引用、已删除版本引用测试均拒绝；前端来源信息与 API 响应逐字段一致。

**提交边界：** citation contract；证据/拒答逻辑；前端来源定位；评估报告。

### 阶段 G：持久化 LangGraph、业务状态与 SSE 恢复（P1）

**目标：** 服务器重启后能够安全恢复工作流状态，客户端断开不会造成状态错乱或重复副作用。

涉及：`backend/app/agents/office_assistant_graph.py`、`backend/app/core/lifespan.py`、PostgreSQL checkpoint 依赖/初始化、chat/session API、SSE 前端和集成测试。

- [ ] 选定与当前 LangGraph 版本兼容的 PostgreSQL checkpointer，使用异步连接池和显式 checkpoint schema 初始化。
- [ ] 每个会话绑定认证用户；读取/恢复 checkpoint 前验证 thread/session 所有权，不信任客户端传入的任意 thread ID。
- [ ] 定义取消、重试、checkpoint 生命周期、敏感字段脱敏/加密和保留期限。
- [ ] 增加集成测试：执行中途保存 checkpoint，重启应用后同用户恢复；其他用户不能读取；并发会话互不覆盖。
- [ ] SSE 事件定义稳定的 event ID、状态和错误语义；断线重连不重复执行已经确认的副作用。
- [ ] 验收：真实 PostgreSQL 环境完成重启恢复演练；状态恢复与断线续接都有测试证据。仅用 InMemorySaver 测试不算通过。

**提交边界：** PostgreSQL checkpointer；会话授权；恢复/取消与 SSE 协议。

### 阶段 H：Agent 编排与受控工具（P1/P2）

**目标：** 把“多节点工作流”升级为有明确职责、权限和可观测执行轨迹的受控 Agent 编排，而非仅增加 agent 名称。

涉及：`backend/app/agents/`、`backend/app/nodes/`、`backend/app/tools/`、`backend/tests/test_agent_*.py`、架构和演示文档。

- [ ] 固定结构化专家输入/输出契约：task_id、状态、答案、引用、错误、耗时/用量；失败与部分成功有明确表示。
- [ ] 仅按受控的意图和依赖图分派知识检索、业务查询、联网研究、写作等专家；高风险工具只接受白名单 schema，不允许模型生成任意 SQL/任意 URL 操作。
- [ ] 对每个工具在服务端复核用户权限、参数、预算、速率、超时和幂等键。
- [ ] 对商旅/外部写操作先提供 dry-run 和用户确认；没有真实供应商 API 前关闭生产下单，不能以本地 mock 宣称已集成。
- [ ] 测试并行和依赖任务、工具超时、部分失败、用户取消、重试去重、预算耗尽和越权调用。
- [ ] 验收：复合任务 trace 能显示规划、授权、工具调用、证据引用、结果汇总和失败原因；副作用工具未经用户确认不得执行。

**提交边界：** 专家输出契约；Supervisor/分派；工具授权与确认；演示场景。

### 阶段 I：模型 Gateway 与可观测性（P1/P2）

**目标：** 模型密钥不进入浏览器；模型路由、配额和调用质量可查看；追踪敏感数据可控。

涉及：`docker-compose.yml`、模型工厂、`backend/app/core/config.py`、请求日志/metrics middleware、LangSmith 配置、`docs/operations/`。

- [ ] 评估并部署独立 LiteLLM Gateway 与管理界面；应用只调用内网 Gateway；浏览器不得持有 provider/Gateway 管理密钥。
- [ ] 配置模型路由、超时、有限重试、并发上限、用户/项目预算和失败降级；管理 API 只对运维网开放。
- [ ] 记录 request_id、匿名化 user/session ID、模型/路由、首 token、完整耗时、token 使用、成本、错误类型和限流。
- [ ] 对 LangSmith trace 实施输入/输出脱敏与 opt-in；在安全测试中确认薪酬、身份证、原始私有文档不进入外部 trace。
- [ ] 为日志、metrics、trace 设置留存、访问控制、告警阈值和故障时的明确降级策略。
- [ ] 验收：本地/测试环境验证一次真实模型调用和 trace；密钥轮换后旧密钥失效；预算/超时/供应商失败都能观察到且不泄漏敏感内容。

**提交边界：** Gateway 部署与调用；请求指标；脱敏 trace 与运维说明。

### 阶段 I-1：生产 API 凭据管理（P1，独立待办）

**目标：** 将 Bocha 等外部服务 API Key 从代码/镜像/普通部署配置迁移到生产凭据管理链路；应用使用 ECS 工作负载身份按最小权限读取，密钥不暴露给浏览器、Git 或日志。

**建议方案：** 阿里云 KMS 凭据管理保存 Secret，ECS RAM 角色只授权读取指定 Secret；应用运行时使用官方 SDK/凭据链获取凭据。详细实现前先核对目标地域、KMS 产品形态、ECS 容器访问 RAM 角色的方式，以及所用 SDK 的当前官方接口，不能假设容器天然继承 ECS 身份。

涉及：`backend/app/core/config.py`、`backend/app/core/lifespan.py`、联网搜索服务/Bocha 客户端、`backend/test_bocha.py`、`backend/.env.example`、`docker-compose.yml`、部署文档和对应凭据加载测试。

- [ ] 排查 Git 当前分支和公开历史中曾出现的 Bocha 凭据；若是真实密钥，先在 Bocha 控制台撤销并轮换。源码删除不等于撤销，历史重写需另行评估并经仓库所有者批准。
- [ ] 在阿里云 KMS 创建生产 Bocha Secret；建立绑定目标 ECS 的专用 RAM 角色，只授予读取该 Secret 所需的最小权限，不创建长期 RAM AccessKey。
- [ ] 实现后端运行时 Secret Provider：地域和 Secret 标识是非秘密配置；凭据值只在后端进程受控内存中使用，不通过 Docker build args、镜像、前端变量、命令行参数或日志传递。
- [ ] 明确本地开发与生产配置边界：本地可由未跟踪的环境变量/文件提供开发 Key；生产 KMS 读取失败、权限不足或 Secret 不存在时必须明确报错/未就绪，不回退到旧 Key、占位 Key 或静默无密钥模式。
- [ ] 确认 Compose/容器访问 ECS RAM 身份的安全边界；限制只有后端工作负载可读取角色凭据，避免前端和不相关容器获得访问能力。
- [ ] 覆盖 Secret Provider 单元测试：成功读取、缺少配置、权限拒绝、KMS 超时、空 Secret、轮换后重新读取；日志断言不得包含 Secret 值。使用 mock/隔离测试，不读取真实生产密钥。
- [ ] 在隔离 ECS 环境完成端到端验收：后端启动并从 KMS 读取成功、Bocha 搜索成功、无 Secret 的日志/镜像检查通过；撤销角色读取权限后服务明确失败或未就绪。
- [ ] 制定轮换流程和回滚步骤：先更新 Secret 版本，再让后端重新读取/滚动重启并验证，最后撤销旧 Bocha Key；记录轮换操作人、时间和结果，不记录密钥内容。
- [ ] 更新部署说明，写明阿里云控制台所需配置、RAM 最小权限原则、运行环境变量名、故障排查与轮换步骤；文档只能使用变量名和示例占位值，禁止粘贴真实凭据。
- [ ] 验收：Git 历史新增提交中无真实密钥；应用代码没有云账号长期 AK；生产后端最小权限读取成功；失败路径 fail-closed；日志、前端静态产物和容器镜像均不包含凭据值。

**执行前需要用户准备：** Bocha 控制台可用权限、目标 ECS 地域与部署方式（Docker Compose/systemd）、阿里云 KMS/RAM 配置权限、可用于验证的隔离环境。任何新旧密钥都由用户自行在供应商/阿里云控制台录入，不发送给 Agent。

**本阶段不做：** 不把 Secret 值写入仓库；不在本地读取用户真实凭据；不在未确认环境前修改生产 ECS、RAM 策略或 KMS 数据；不自动重写公开 Git 历史。

### 阶段 J：部署、性能、备份恢复与回滚（P1）

**目标：** 在目标硬件或明示的等价环境上证明系统能部署、承受目标负载并可恢复。

涉及：`docker-compose*.yml`、`Dockerfile*`、部署配置、负载脚本、备份/恢复脚本、`docs/operations/`。

- [ ] 生产镜像关闭开发热重载，使用非 root 用户；数据库、Redis、Milvus、管理 API 不暴露公网；TLS 由受控入口终止。
- [ ] 增加 liveness/readiness；readiness 检查数据库、Milvus 和必要依赖；关键依赖失效时 fail-closed，不切到样例库。
- [ ] 建立 10 并发负载脚本，先用 1,000 文档/约 10,000 chunk，再尝试 10,000 文档/约 100,000 chunk；压力语料明确标记来源。
- [ ] 分别输出检索 p95、首 token p95、完整响应 p50/p95、错误/超时率、token 成本和资源占用；检索 `< 500 ms`、首 token `< 2 s` 作为暂定门槛。
- [ ] 为 Postgres、原始文档、必要配置材料提供加密异机备份及恢复清单；Milvus 作为可重建派生索引记录重建模型与数据版本。
- [ ] 约定并确认 RPO/RTO；建议初始讨论值为 RPO `≤ 24 小时`、RTO `≤ 4 小时`，未获用户确认前不视为 SLA。
- [ ] 在隔离环境执行全量恢复和版本回滚，验证登录、权限、上传、检索、引用、checkpoint 与任务恢复。
- [ ] 验收：从干净主机按文档部署成功；备份恢复结果有时间和校验记录；回滚后旧应用与数据库 schema 兼容；负载结果有完整环境说明。

**提交边界：** 生产部署基线；监控/负载；备份恢复演练；回滚演练。

### 阶段 K：开源项目文档与发布质量（最后）

**目标：** 仓库文档与实际实现一致，使用户能够理解、部署、验证和参与维护项目。

涉及：`README.md`、`docs/`、`CHANGELOG.md`、贡献指南、演示数据/脚本（仅使用授权或合成数据）。

- [ ] 绘制真实架构图，覆盖认证、API/SSE、LangGraph、RAG、Milvus/Postgres、worker、Gateway 和信任边界。
- [ ] 提供可重复运行的端到端示例：登录、按权限检索、查看 chunk 引用、验证不可答问题拒答、生成评测报告和 trace。
- [ ] 发布检索对照实验报告：四种检索策略、数据集/参数、指标变化、失败案例、延迟/成本权衡。
- [ ] 编写故障恢复操作手册：重启 worker/应用后恢复 checkpoint/任务；说明支持范围和已知限制。
- [ ] 更新 README、部署指南、贡献指南和变更记录；所有规模、指标、组件与效果只陈述**已运行并有证据**的结果，目标值明确标注为目标。
- [ ] 验收：未参与开发的用户能按文档完成本地启动、测试、核心评测与演示；每个公开数字都能关联带版本的报告或测试证据。

## 4. 依赖关系和推荐顺序

```text
A 测试隔离/数据保护
  └─ B 账号、迁移与 ACL
      ├─ C 统一接入与可恢复任务
      │   └─ D 黄金评测集
      │       ├─ E 混合检索对照
      │       └─ F 引用/证据与拒答
      └─ G 持久化 checkpoint
          └─ H 受控多 Agent 工具
I Gateway/观测 与 C–H 并行，但生产密钥/敏感 trace 验收受 B 约束
I-1 生产凭据管理可与 I 并行；ECS 运行时验收依赖部署环境与阿里云权限
J 部署、性能、恢复依赖 B–I 与 I-1 的稳定接口和验收版本
K 开源项目文档与发布质量最后汇总 A–J、I-1 的实际结果
```

建议先交付 A–D 的小闭环：测试不污染数据、用户 ACL 可证明、上传/检索链路统一、黄金集能稳定产出基线。再以实测结果驱动 E/F；不要在没有基准的情况下先调一堆检索参数。

## 5. 验收报告模板

每次质量或容量验收至少记录：

```text
日期/提交版本：
测试环境（CPU、内存、网络、容器/云规格）：
语料来源与授权状态：
唯一文档数 / 可检索文档数 / chunk 数：
文档解析器、chunk 策略、embedding 模型：
Milvus 版本、schema、索引和检索参数：
评测集版本 / 样本总数 / 各类别样本数：
检索配置（Dense/BM25/RRF/Reranker）：
Recall@5 / MRR@10 / nDCG@10：
编号与专有名词 Recall@5：
引用准确率 / 关键结论覆盖率：
无答案拒答准确率 / 误拒率：
越权召回数（必须为 0）：
并发数 / 持续时间 / 请求总数 / 错误率：
检索 p50/p95 / 首 token p50/p95 / 完整响应 p50/p95：
token 用量与单请求成本：
失败样例、偏差、未达门槛项：
结论：通过 / 未通过 / 受限通过（说明限制）：
```

## 6. 需用户提供或确认

- [ ] 确认角色权限矩阵，尤其跨部门知识管理员、经理下属关系、项目文档和私有文档的规则。
- [ ] 提供可授权使用的语料来源及格式；说明门户新闻/内部知识文档是否允许复制、索引、外部模型处理。
- [ ] 确认黄金集问题是否可由用户/领域人员标注；提供脱敏样本和标注人复核机制。
- [ ] 确认是否要接真实商旅供应商 API；如暂时没有，项目中将该能力标为关闭/演示，不实现真实下单。
- [ ] 确认 Gateway/模型供应商、部署域名/TLS、云服务器规格、告警渠道；密钥仅通过本地密钥管理或服务器环境配置提供，不粘贴到聊天。
- [ ] 确认 RPO/RTO 和备份保存位置；在确认和恢复演练前不执行生产数据迁移或服务器覆盖。

## 7. 完成判定与对外说明边界

- [ ] 阶段 A–F 验收后，项目介绍可说明已实现权限隔离、混合检索与量化评测，并附真实指标和语料规模。
- [ ] 阶段 G–I 验收后，项目文档可说明持久化 Agent 状态、受控工具和模型调用治理；同时区分单机部署与高可用集群。
- [ ] 阶段 J 恢复、负载和回滚验收后，才可公布对应硬件环境下的容量、延迟和恢复指标。
- [ ] “门户上万条”“Recall 提升 X%”“零越权”“生产级”等公开表述必须有数据来源、测试报告和可复现实验；没有证据时不得写成已完成事实。
- [ ] 任何指标低于目标时，保留原始结果与改进记录；不删除困难样本、不只展示最好一次运行，也不把目标值写成实测值。

---

## 实施者交接说明

本文件是总待办和验收门槛，不授权直接对云服务器、生产数据库、真实商旅系统执行写操作。每个阶段开始前应在独立 worktree 内复核文件路径和当前改动，按 TDD 先写能复现缺口的测试，再实现、运行针对性测试和全套回归；阶段交付应独立审查和提交。跨多个独立子系统的详细实现可在开始该阶段时拆成独立计划，避免一次性大型变更。
