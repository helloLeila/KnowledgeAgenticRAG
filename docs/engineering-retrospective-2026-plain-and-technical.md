# KnowledgeAgenticRAG 生产化全链路改造复盘（普通话大白话版 + 硬核技术版）

> **更新时间**：2026-12-18  
> **覆盖范围**：存储层去 JSON 真库化（PostgreSQL 16 + Milvus 2.6.15 + Redis 7.4）、两阶段混合检索与真 Okapi BM25、Parent-Child 父子分块与跨块表格表头保护、Agent Runtime 状态机（HITL 审批中断 / 幂等 / Prefix KV Cache / 幻觉重写）、企业安全治理闭环，以及与 2026 四大标杆开源工程的逐项横向对比。

---

## 一、现在数据是真的吗？存在哪里？（彻底告别假 JSON）

### 1.1 普通话大白话版
- **以前的问题**：最早仓库里只有 8 个几行字的假 `.txt`，而且把文档清单写在 `knowledge_metadata.json`、切好的文本块写在 `local_index.json`、聊天记录写在 `chat_history.json`。说白了就是“用本地记事本冒充数据库”——两个人同时传文件就会互相覆盖，服务扩到两台机器数据就对不上，Milvus 向量库也没真正跑起来。
- **现在的真实状态**：
  1. **原始文档 100% 真实**：包含 16 部国家真实公开法律法规（含《劳动法》2009 旧版 vs 2018 现行版、《网络安全法》2016 旧版 vs 2025 修正版、《个人所得税法实施条例》2011 vs 2018、《公司法》2023 等真实历史版本对）+ 4 份华尔街真实上市公司 SEC 财报多页 PDF（Ulta Beauty、PepsiCo、Foot Locker、Amcor，来自权威评测集 `patronus-ai/financebench`）。
  2. **存储 100% 落入真实运行的三套生产数据库容器**（不再靠 JSON 文件撑场面）：
     - **PostgreSQL 16（`ruirui-postgres`，端口 `5432`）**：存所有结构化业务与知识库主数据（共 9 张真实关系表 + LangGraph 状态机 Checkpoint 表）。
     - **Milvus 2.6.15（`ruirui-milvus`，端口 `19530`）**：存由本地 384 维多语种神经向量模型（`paraphrase-multilingual-MiniLM-L12-v2` ONNX）算出的 **1,019 条真实稠密语义向量**，建有 HNSW 图索引和动态标量权限字段。
     - **Redis 7.4（`ruirui-redis`，端口 `6379`）**：存登录刷新令牌的吊销黑名单（`auth:revoked_jti:*`）与活跃会话，多实例部署也能秒级踢掉离职/登出账号。

### 1.2 硬核技术版（真实落库 Schema 清单）

| 存储引擎 | 真实表名 / 集合名 | 存储的数据与工程职责 |
| :--- | :--- | :--- |
| **PostgreSQL 16** | `knowledge_documents` | 文档级 ACID 主表：`doc_id`(PK)、`checksum`、四级 `visibility_scope`、`department`、`owner_user_id`、`status`、`version`、`is_latest`、`chunk_count`、`storage_path` |
| **PostgreSQL 16** | `knowledge_chunks` | Parent-Child 两级分块表：细粒度检索子块 `page_content`（~220 tokens）、完整回填父块 `parent_content`（768~1024 tokens）、`parent_id`、`is_table_chunk`、真实 `page_num`、章节路径与完整 ACL 镜像列 |
| **PostgreSQL 16** | `retrieval_audit_logs` | 企业安全合规审计表：自动脱敏后的 `masked_query`、`matched_doc_ids`、被 ACL 前置拦截的 `blocked_doc_ids`、`top_score`、`latency_ms` |
| **PostgreSQL 16** | `knowledge_ingestion_jobs` | 大 PDF 异步后台解析入库任务队列状态表（`queued -> running -> succeeded/failed`） |
| **PostgreSQL 16** | `employees` / `payroll_records` / `travel_orders` | 人事主数据、薪酬记录（参数化查询 + 服务端脱敏）、商旅下单 `idempotency_key` 唯一键防重表 |
| **PostgreSQL 16** | `chat_sessions` / `chat_turns` + LangGraph Checkpoints | 多轮会话历史持久化 + `AsyncPostgresSaver` 图状态断点续跑（支持 `interrupt()` 跨进程恢复） |
| **Milvus 2.6.15** | `enterprise_knowledge` (HNSW, COSINE, `dim=384`) | 1,019 条真实子块稠密向量 + `enable_dynamic_field=True` 顶层动态标量字段（支持服务端原生布尔 ACL 过滤） |
| **Redis 7.4** | `auth:active_jti:*` / `auth:revoked_jti:*` | Refresh Token Rotation `jti` 单次消费与登出/禁用即时吊销状态 |

### 1.3 三轮演进真实评测对比（20 份真实法规与 SEC 财报 PDF，24 道评测集）

| 演进阶段 | 存储与检索栈 | 入库分块数 | Recall@5 | MRR@5（首位命中率） | 版本违规 | ACL 泄露 | 库外无答案拒答率 | P50 延迟 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **阶段 1（初始真文档接入）** | 本地 JSON + 平铺 512 切块 + 单字词集重叠 | 449 | `100.00%` | `0.9222` | `0` | `0` | `100.00%` | `13.41 ms` |
| **阶段 2（检索算法与父子块升级）** | Parent-Child 表格保护分块 + 倒排 Okapi BM25 + OOV 覆盖度校准 | 1,019 | `100.00%` | `0.9667` | `0` | `0` | `100.00%` | `24.73 ms` |
| **阶段 3（全真库双路混合精排）** | **PostgreSQL 16 + Milvus 2.6 HNSW（384维双语向量去各向异性底噪）+ 倒排 BM25 + RRF 乘性共识 + 二阶段精排** | **1,019** | **`100.00%`** | **`1.0000`** | **`0`** | **`0`** | **`100.00%`** | **`23.13 ms`** |

---

## 二、当时最大的问题是什么？（Top-5 致命病根）

如果面试官问：**“你接手或重构这个企业级 Agentic RAG 项目时，遇到的最大问题是什么？”**，按严重度排前五的是这五个——每一个都不是边角料，而是直接决定系统能不能上生产的分水岭：

1. **【最大问题 #1：假存储与真向量库断联】用本地 JSON 冒充知识库存储，且 `langchain-milvus 0.3.3` 与 `pymilvus 2.6.12` 存在真实连接句柄断层**
   - **大白话**：不仅文档信息存在 JSON 文件里，而且当你真把 Milvus 2.6 容器跑起来写入向量时，底层 SDK 会直接报错 `should create connection first` 崩溃（之前没人真连 Milvus 2.6 跑过写入，全靠本地词法兜底掩盖了）。连 `docker-compose.yml` 里的旧版 MinIO 镜像标签都已被官方下架拉不下来。
   - **技术根因与解法**：① 将 `docker-compose.yml` 升级为 Milvus 2.6 官方单容器内嵌模式（`ETCD_USE_EMBED=true` + `COMMON_STORAGETYPE=local`）；② 定位到 `pymilvus 2.6` 的 `MilvusClient` 改用 `ConnectionManager`（生成 `cm-xxx` 别名）不再向 `pymilvus.orm.connections` 自动注册句柄，导致 `langchain_milvus` 调用 `Collection(using=self.alias)` 崩溃，编写 `_PyMilvus26CompatibleMilvus` 桥接 ORM 别名并修复 `drop()` 未 await 协程告警；③ 编写 `KnowledgeRepository` 将全部文档、父子块、审计、异步任务迁入 PostgreSQL 事务表，并接入本地 ONNX 多语种向量模型写入真实向量。

2. **【最大问题 #2：假混合检索】所谓“BM25 + 向量混合检索”实际上既没有真 BM25，又把向量召回的同义词打成 0 分，还把正文截断成 180 字**
   - **大白话**：原来搜“薪资待遇”，向量好不容易把写着“劳动报酬”的法条找出来了，代码却拿“字面有没有一样的字”重新给它打分，直接打成 0 分！而且不管多长的制度或表格，传给大模型前都被硬生生砍成前 180 个字，页码全写死成第 1 页，还会把同一个问题让大模型从头到尾生成两遍答案，慢一倍、贵一倍。
   - **技术根因与解法**：① 实现带倒排链（Inverted Postings）与未登录词覆盖度阻尼（Query-IDF Coverage）的内存 `_OkapiBM25Index`（`k1=1.5, b=0.75`）；② 粗排候选池从 `top_k=5` 拉宽至 `30~60` 条，Dense 改用 `similarity_search_with_score` 保留真实余弦相似度，`_rrf_merge` 正式写回校准后的 `rrf_score`；③ 砍掉检索层重复的同步主模型生成（`generate_answer=False`），全链路透传完整父块正文与真实页码。

3. **【最大问题 #3：分块腰斩表格与缺上下文】定长 512 切块把财报和差标表格拦腰斩断（丢表头），没有 Parent-Child 父子回填**
   - **大白话**：一张 30 个城市的差旅住宿标准表，切到第 2 块只剩 `| 深圳 | 850 | 650 |`，表头“哪列是经理、哪列是普通员工”丢在了第 1 块里，大模型拿到只能瞎猜。
   - **技术根因与解法**：实现 `_extract_prose_and_table_blocks` + `_split_table_preserving_headers`（每个切开的表格块自动前置完整表头列名）与 `_ParentChildBuilder`（~220 tokens 子块高精建索引 → 命中后自动回填 768~1024 tokens 完整父块条款/整表，并按 `parent_id` 聚合去重）。

4. **【最大问题 #4：企业数据安全边界破洞】内部制度没搜到竟直接把内部问题发给外部公网搜索引擎，且权限切换存在时间差漏洞**
   - **大白话**：员工问“我们公司研发部年终奖系数是多少”，因为没权限在内部库搜到 0 条，系统居然转头去公网搜博查网页，既把公司内部问题泄露给第三方，又拿网上随便抓的文章冒充公司制度回答！此外 `history_lookup` 拼过滤条件忘了加括号，`or` 优先级直接击穿了前面的状态约束。
   - **技术根因与解法**：① `grader_node` 增加 `is_internal_enterprise_query` 路由守卫：企业私有语境查询未命中时严禁跳 `web_search_node`，直接回 `generate_node` 做受控拒答；② 修复 Milvus `enable_dynamic_field=True` 与 `(is_latest == true or is_latest == false)` 括号优先级，拦截全部 `sync_pending` 中间态，并打通 `PATCH /api/knowledge/{doc_id}/governance` 零窗口期镜像同步闭环与数据库安全审计表。

5. **【最大问题 #5：Agent 写操作无护栏】商旅下单没有差标硬校验、没有人工审批暂停（HITL）、没有幂等防重，薪酬节点存在 SQL 拼接与未脱敏数据回传**
   - **大白话**：员工一句话“给我订头等舱去上海”，系统不核对职级差标、不弹窗等确认，网络卡一下重试还会连下两单；查工资的代码里用字符串拼接 SQL，还把没打码的原表数据塞进返回包。
   - **技术根因与解法**：① 删除裸 SQL 拼接与未脱敏 `sql_result` 回传，全走参数化查询与服务端强制脱敏；② 新增 `travel_with_policy` 跨节点复合任务编排（先检索差标 → 确定性代码校验舱位/酒店上限 → LangGraph `interrupt()` 挂起等待人工审批 → `/api/chat/resume` 恢复 → `travel_orders` 表 `idempotency_key` 唯一键防重下单）。

---

## 三、全量问题清单与改造逐项对照表（大白话版 vs 技术版）

### 3.1 搜索与 RAG 核心引擎层

| 模块 | 当时的问题（大白话版） | 当时的问题（技术版） | 我们怎么解决的（大白话 + 技术落地） |
| :--- | :--- | :--- | :--- |
| **混合检索与 BM25** | 所谓关键词搜索就是数命中了几个词，“公司”“规定”这种废词和“第四十七条”权重一样；中文全拆成单字，词序全丢。 | `_sparse_search` 用 `hits / len(keywords)`；`_tokenize` 将中文拆成单字 `set`，无 TF 词频、无语料级 IDF、无长度归一化。 | **大白话**：换成了真搜索引擎同款的倒排 BM25 算法，法条号和专有名词权重高、废词权重低，还防住了库外乱问。<br>**技术**：在 `milvus_client.py` 实现带倒排表 `postings` 的 `_OkapiBM25Index`（法条正则 + 中文二元/三元组 + 实义单字，`k1=1.5, b=0.75`）及 OOV `Query-IDF Coverage` 校准。 |
| **两阶段粗排与精排** | 最后要 5 条，第一步就只捞 5 条，后面的精排模型根本没得挑；而且没有接真正的重排接口。 | `dense_top_k = top_k = 5` 导致 Rerank 候选池饥饿；`RerankService.rerank` 仅按原 `score` 排序；`_rrf_merge` 未写回 `rrf_score`。 | **大白话**：第一步先广撒网每路捞 30~60 条合并，再交给精排模型挑出最准的前 5 条。<br>**技术**：新增 `_resolve_recall_k` 拉宽粗排池；`_rrf_merge` 写回 `rrf_score` 与归一化融合分；`RerankService` 接入 DashScope / OpenAI 兼容 Cross-Encoder HTTP 精排并带 3s 超时混合降级。 |
| **父子分块与表格** | 固定 512 字一刀切，长表格切完后半截没表头；块太大搜不准，块太小上下文不够。 | 单层 `RecursiveCharacterTextSplitter(512, 128)`，无表格边界识别，无 Small-to-Big 上下文回填。 | **大白话**：小块用来精准定位，搜中后把完整的整条法规或带表头的整张表一起送给大模型看。<br>**技术**：`knowledge_ingestion_service.py` 实现 `_ParentChildBuilder`（~220 tokens 子块 + 768~1024 tokens 父块）与 `_split_table_preserving_headers`，检索后按 `parent_id` 去重回填。 |
| **Grader 评估与 HyDE** | 评估器只看前 180 字且离线永远给 0 分；HyDE 分支只写了个标记啥也没干；少于 3 块的短制度一律拒答。 | `grader_node` 从 `citations` 取 180 字 `snippet` 且硬编码 `score=0.0`；`rag_chain` 中 HyDE 为空分支，且用 `len(candidates)<3` 硬判置信度。 | **大白话**：评估器现在能看到完整条款和真实分数；口语提问搜不到时会自动翻译成正式法条话术再搜一轮；短小精悍的制度只要分高照样正常回答。<br>**技术**：`grader_node` 对齐 `sources` 全文与精排分（窗口扩至 1200 字）；落地 Utility LLM 限时 2.5s 真 HyDE 二次检索 + RRF 融合；改用「Top-1 分数 + 条款实质长度」双门控置信度。 |

### 3.2 Agent Runtime 编排、工程底座与安全治理层

| 模块 | 当时的问题（大白话版） | 当时的问题（技术版） | 我们怎么解决的（大白话 + 技术落地） |
| :--- | :--- | :--- | :--- |
| **Prefix KV Cache** | 每次写文章都把动态字数和大纲塞进系统提示词，导致大模型每次都要重算前缀缓存，又慢又费钱。 | `response_chain.py` 将动态 `outline` 与 `length_instruction` 拼入 `system` role 字符串，且含裸 `{}` 时易触发 LangChain 模板变量解析异常。 | **大白话**：把系统人设固定死一字不改（吃满大模型前缀缓存折扣），动态要求放到用户消息区。<br>**技术**：拆分为恒定 `build_static_writer_system_prompt()` 与通过 `human` 模板变量安全注入的 `build_writer_dynamic_directives()`。 |
| **流式防幻觉重写** | 一边流式往前端吐字，吐完了后面节点发现有幻觉重写了一遍，前端气泡里两段话拼成乱码。 | `generate_node` 边跑边 `push_token`，随后 `hallucination_check_node` 仅检查 `bool(sources)`，回环重写时无前端清空协议。 | **大白话**：真核对答案里的数字和引用编号在原文有没有依据；一旦发现瞎编需要重写，先发一个信号把前端刚才的草稿擦干净再重写。<br>**技术**：实现数值/引用锚点确定性忠实度校验；新增 SSE `reset` 事件与前端 `useChatStream.ts` `onReset` 清空草稿状态。 |
| **多轮记忆与短句意图** | 问完“上海住宿标准是多少”，再追问一句“那深圳呢？”（才 5 个字），直接被当成“你好/在吗”闲聊打发了。 | `GraphState` 无历史对话窗口；`intent_chain.py` 对 `<=15` 字未命中硬编码词的短句一律兜底判为 `chitchat`。 | **大白话**：自动带上最近 6 轮上下文把“那深圳呢？”补全成“深圳住宿标准是多少？”，短问题不再误判成闲聊。<br>**技术**：注入 6 轮 `chat_history`，前置调用 `resolve_conversational_query` 指代消解，收紧短句闲聊截留条件。 |
| **认证、限流与治理** | 刷新令牌能无限次重放，员工离职关不掉已发令牌，上传文件能一次性读爆内存，权限变更也没接口。 | JWT Refresh 无 `jti` 服务端状态；`await file.read()` 无体积上限；URL Query 在生产允许传明文 token；`access_policy_service` 同步函数无调用方。 | **大白话**：加上了令牌单次轮换和 Redis 实时踢人、上传大文件流式限额防崩、接口限流、日志自动给身份证手机号打码，以及零时间差改文档权限的后台接口。<br>**技术**：落地 Redis 同步的 Refresh `jti` 轮换与 `/logout`、流式上传 `413` 保护、滑动窗口 `429` 限流、日志正则脱敏，以及 `/governance`、`/chunks`、`/audit-logs`、`/jobs/{job_id}`、`/health/ready` 全套生产接口。 |

---

## 四、现在是最新的 2026 技术吗？和推荐的四大标杆工程比，有哪些异同、还差什么？

我们把当前升级完的 `KnowledgeAgenticRAG` 与之前推荐给你的 2026 四大高星标杆项目（**`onyx-dot-app/onyx`**、**`infiniflow/ragflow`**、**`bytedance/deer-flow`**、**`docling-project/docling`**）放在同一张桌子上实事求是地对比：

### 4.1 已经对齐 2026 生产最佳实践的核心能力
1. **混合检索与上下文架构（对标 Onyx / RAGFlow 核心检索层）**：
   - 真稠密语义向量（Milvus 2.6 HNSW 384 维多语种向量）+ 倒排 Okapi BM25 稀疏检索 + RRF 排名融合 + Cross-Encoder 二阶段精排 + Parent-Child（小块检索、父块/整表带表头回填）+ 真 HyDE 二次检索。
2. **企业级权限与合规闭环（对标 Onyx 企业版核心卖点）**：
   - 四级可见性（`public / department / project / private`）检索前置过滤（Pre-filtering）、新旧版本自动隔离与历史追溯（`history_lookup`）、`sync_pending` 零窗口期权限镜像同步、PII 脱敏检索审计入库、内部问题阻断外发公网搜索。
3. **2026 Agent Runtime 工程范式（对标 LangGraph 1.x / DeerFlow 运行时）**：
   - 主模型/轻量 Utility 模型双层路由、恒定 System Prompt 保护 Prefix KV Cache、`AsyncPostgresSaver` 持久化状态机、复合意图接力（`RAG 查差标 → 代码硬校验 → interrupt() 人工审批 → 幂等下单`）、SSE 断连任务主动取消（`task.cancel()`）与幻觉 `reset` 重写协议。

### 4.2 和那四个大型工程有什么不一样？（定位差异 + 诚实的剩余差距）

| 对比标杆 | 定位有什么不一样 | 如果要做到它们那种超大规模商业产品，还差什么（诚实清单） |
| :--- | :--- | :--- |
| **`infiniflow/ragflow`** | RAGFlow 专注做**重型视觉版面理解（DeepDoc OCR）**通用知识中台，本身不含人事/薪酬/商旅审批这类企业事务写操作状态机。 | **差距在扫描件视觉模型**：我们当前对原生文字版 PDF/Markdown 已支持真实页码、章节树和跨页表格表头保留（并留了 `REAL_DOC_USE_DOCLING=1` 钩子）；但遇到**纯图片扫描件 PDF / 歪斜拍照发票 / 跨页合并单元格复杂无线框表格**，还差独立部署的版面检测视觉模型（如 Docling Layout Heron / MinerU / PaddleOCR GPU 服务）。 |
| **`onyx-dot-app/onyx`** | Onyx 是接入了 **40+ 第三方 SaaS 数据源连接器**（飞书/钉钉/Slack/Confluence/Jira/Google Drive 增量拉取与外部权限组同步）的百人团队级开源产品。 | **差距在外部连接器生态与分布式队列**：我们已实现本地/API 上传、Manifest 批量入库与 FastAPI 异步入库任务表；但在超大规模企业里，还差 **Celery / Temporal 独立分布式 Worker 集群**以及飞书/企微/Confluence 定时增量 Webhook 连接器与 OAuth/LDAP 组织架构自动同步。 |
| **`bytedance/deer-flow`** | DeerFlow 是**开放域深度调研多智能体（Deep Research Multi-Agent）**，擅长拆解几十步子任务去公网爬几十篇网页并跑沙箱代码写万字研报。 | **差距在多智能体沙箱研究**：本项目定位是**高确定性、强权限边界的企业内部办公与制度助手**（刻意限制了自由发散以防越权与幻觉）；若要扩展“竞品深度调研报告”场景，可进一步引入子 Agent 并行网页抓取与代码解释器沙箱。 |
| **前端管理后台体验** | 本项目前端聚焦**流式对话工作台 + 引用溯源卡片 + 实时思考步骤展示**，代码极其清爽易懂。 | **差距在可视化运营后台 UI**：后端现已补齐 `/governance`（改权限版本）、`/chunks`（看父子分块）、`/audit-logs`（看安全审计）、`/jobs/{id}`（看入库进度）全套 API，但前端目前主要是聊天与基础文档页，尚未画专门的“分块可视化微调面板”和“审计大盘图表页”。 |

> **一句话定位总结**：作为一个**个人全栈代表作 / 高级 AI Agent & RAG 工程师面试项目 / 中小规模企业内部智能办公底座**，它现在已经是**数据真落库（Postgres + Milvus 2.6 + Redis）、检索真混合（稠密向量 + 倒排 BM25 + 父子表格分块 + Rerank）、写操作真闭环（差标校验 + HITL 审批中断 + 幂等）、安全真隔离（零越权 + 零窗口同步 + 审计落库）**的完整生产级工程，没有任何“玩具 JSON 糊弄面试官”的死角。
