# KnowledgeAgenticRAG — 企业级受控 Agent Runtime 与双存储混合检索平台

面向企业内部制度问答、薪酬人事查询与商旅事务办理的生产级 **Agentic RAG + 受控事务状态机** 全栈工程（FastAPI + LangGraph 1.x + PostgreSQL 16 + Milvus 2.6 + Redis 7.4 + Vue 3 / TypeScript）。

区别于常见的“单层切块 + 本地 JSON/文件向量库 + 无权限无护栏”原型，本项目将**两阶段混合检索（稠密双语语义向量 + 倒排 Okapi BM25 + 父子分块与跨块表格表头保护）**、**四级权限零窗口镜像同步与脱敏审计**、以及**高危写操作人机协同中断恢复（LangGraph `interrupt()` HITL + 唯一幂等键防重）**完整闭环在真实数据库之上，并在前端提供全链路可视化透视台。

---

## 核心实测指标（20 份真实法规与 SEC 财报 PDF / 1,019 个父子分块）

评测语料由 **16 部国家真实公开法律法规**（含《劳动法》2009 vs 2018、《网络安全法》2016 vs 2025、《个税法实施条例》2011 vs 2018 三组真实历史废止版本对，以及 `private` 级《公司法》2023）与 **4 份 `patronus-ai/financebench` 上市公司 SEC 8-K / 季报真实多页财务 PDF** 组成，数据全量存储于在线 **PostgreSQL 16 + Milvus 2.6.15**：

| 演进阶段 | 存储与检索引擎配置 | 入库子块数 | Recall@5 | MRR@5（首位命中） | 旧版违规命中 | ACL 越权泄露 | 库外无答案拒答率 | 检索延迟 P50 / P95 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **基线 v1** | 平铺 512 切块 + 单字词集重叠 | 449 | `100.00%` | `0.9222` | `0` | `0` | `100.00%` | `13.4 ms / 21.6 ms` |
| **升级 v2** | Parent-Child 表格保护分块 + 倒排 Okapi BM25（OOV 覆盖度阻尼） | 1,019 | `100.00%` | `0.9667` | `0` | `0` | `100.00%` | `24.7 ms / 28.0 ms` |
| **生产态 v3** | **PostgreSQL 16 + Milvus 2.6 HNSW（384维双语向量去各向异性底噪）+ 倒排 BM25 + 乘性 RRF + 二阶段精排** | **1,019** | **`100.00%`** | **`1.0000`** | **`0`** | **`0`** | **`100.00%`** | **`23.1 ms / 32.4 ms`** |

- 深度架构与排障复盘（含通俗大白话版 + 硬核技术源码版）：[docs/engineering-retrospective-2026-plain-and-technical.md](docs/engineering-retrospective-2026-plain-and-technical.md)
- 真实文档离线评测报告：[docs/evaluation/2026-12-18-real-doc-baseline.md](docs/evaluation/2026-12-18-real-doc-baseline.md)
- 分 PR 生产化改造方案：[docs/superpowers/plans/2026-12-18-production-upgrade-and-interview-readiness.md](docs/superpowers/plans/2026-12-18-production-upgrade-and-interview-readiness.md)

---

## 系统架构图

### 1. LangGraph 受控 Agent Runtime 状态机（含复合意图接力、HITL 审批中断与幻觉重写）

```mermaid
flowchart TD
    UserReq["用户请求 / 多轮追问"] --> Coref["指代消解 (最近6轮滑动窗口)<br/>intent_router_node"]
    Coref -->|knowledge| RAG["两阶段混合检索<br/>knowledge_rag_node"]
    Coref -->|travel_with_policy| RAG
    Coref -->|salary / personal| AuthGate["RBAC 权限核验<br/>auth_check_node"]
    Coref -->|travel| Travel["差标硬校验 + interrupt() 审批 + 幂等下单<br/>travel_booking_node"]
    Coref -->|web_research_write| WebSearch["联网检索 (天气/实时资讯)<br/>web_search_node"]
    Coref -->|direct_write / chitchat / clarify| Planner["写作大纲规划 / 快速直出<br/>planner_node"]

    RAG --> Grader["1200字父块相关性评估<br/>grader_node"]
    Grader -->|travel_with_policy 携带差标制度| Travel
    Grader -->|relevant=True| Gen["单次流式生成 (恒定 System Prompt 保护 KV Cache)<br/>generate_node"]
    Grader -->|relevant=False 且属企业内部问题| Gen
    Grader -->|relevant=False 且属公开通用知识| WebSearch

    AuthGate -->|通过| BizDB["PostgreSQL 参数化查询 + 服务端脱敏<br/>salary / personal_info_node"]
    AuthGate -->|越权拒绝| Gen
    BizDB --> Gen
    Travel -->|挂起保存至 Postgres Checkpoint| HITL["前端商旅行程确认单<br/>POST /api/chat/resume 恢复"]
    HITL --> Travel
    Travel -->|已完成或驳回| Gen
    WebSearch --> Planner
    Planner --> Gen

    Gen --> GroundCheck["数值与引用锚点忠实度核验<br/>hallucination_check_node"]
    GroundCheck -->|未通过: 推送 SSE reset 清屏后重写| Gen
    GroundCheck -->|核验通过| Done["持久化会话 + 推送引用与检索透视快照"]
```

### 2. 两阶段混合检索、Parent-Child 表格保护与零窗口 ACL 治理引擎

```mermaid
flowchart LR
    subgraph Ingest["文档接入与两级分块层"]
        RawDoc["真实 PDF / Markdown / Word"] --> Parser["章节树与真实页码解析<br/>(pypdf / 原生章节 / 可选 Docling)"]
        Parser --> TableGuard["跨块表格识别与完整表头自动注入"]
        TableGuard --> PCBuilder["Parent-Child 两级构建器<br/>子块 ~220 tok / 父块 768~1024 tok"]
    end

    subgraph Storage["双存储与零窗口同步层"]
        PG["PostgreSQL 16<br/>knowledge_documents / knowledge_chunks<br/>retrieval_audit_logs / ingestion_jobs"]
        Milvus["Milvus 2.6.15 HNSW<br/>384维多语种稠密向量 + 动态标量列"]
        BM25["内存倒排 Okapi BM25<br/>法条复合词 + 中文二元组 + 预分词集"]
    end

    subgraph Search["在线两阶段混合检索层"]
        Rewrite["查询改写 / 同义重试 / 真 HyDE 二次扩写"]
        ACL["四级 ACL 前置过滤 (Pre-Filtering)<br/>public / department / project / private<br/>拦截一切 sync_pending 与过期版本"]
        Calib["分数去失真校准<br/>余弦去各向异性底噪 (cos-0.32)/0.68<br/>BM25 OOV 查询信息覆盖度阻尼"]
        RRF["乘性共识 RRF 融合 (k=60)"]
        Rerank["Cross-Encoder / 本地混合二阶段精排"]
        Backfill["按 parent_id 聚合去重<br/>自动回填完整父条款或整张表格"]
    end

    PCBuilder --> PG
    PCBuilder --> Milvus
    PG --> BM25
    Rewrite --> ACL
    ACL --> Milvus
    ACL --> BM25
    Milvus --> Calib
    BM25 --> Calib
    Calib --> RRF --> Rerank --> Backfill
```

---

## 核心工程特性与可视化工作台

### 1. 真数据库持久化架构（零 JSON 伪存储）
- **PostgreSQL 16（9 张业务与治理关系表 + LangGraph Checkpoint）**：
  - `knowledge_documents` / `knowledge_chunks`：ACID 事务存储文档版本、checksum、子块检索文本、回填父块正文、表格标记与完整 ACL 镜像字段；
  - `retrieval_audit_logs`：自动对查询中的手机号、身份证号、工号脱敏，记录命中文档 `matched_doc_ids` 与被 ACL 拦下的 `blocked_doc_ids`；
  - `knowledge_ingestion_jobs`：支持大 PDF `async_mode=true` 后台异步解析队列与前端实时轮询；
  - `employees` / `payroll_records` / `travel_orders` / `chat_sessions` / `chat_turns`。
- **Milvus 2.6.15（单容器内嵌 Etcd + Local Storage）**：内置 `LocalFastEmbedEmbeddings`（384 维中英双语 ONNX 模型，无需外部付费 Embedding Key 即可开箱生成真实语义向量），并内置 `_PyMilvus26CompatibleMilvus` 解决 `pymilvus 2.6` 新版 `ConnectionManager` 与 `langchain-milvus 0.3` 的 ORM 别名兼容问题。
- **Redis 7.4**：存储 JWT Refresh Token Rotation 的单次消费与登出吊销 `jti` 黑名单。

### 2. 一眼可看的前端工程透视与交互面板
- **对话气泡「检索链路透视（X-Ray Drawer）」**：任意知识问答旁点击 **「检索链路透视」**，即可侧滑查看原始/改写查询、Milvus 前置 ACL 过滤表达式、四阶候选漏斗（`Dense 粗排 -> 倒排 BM25 -> RRF 融合 -> 精排去重`），并**左右双栏对照「~220 tokens 命中子块」与「回填给大模型的完整父条款/带表头表格」**。
- **内联「商旅行程人工确认单（HITL Approval Card）」**：当商旅请求通过职级差标硬校验并触发 LangGraph `interrupt()` 时，对话流内直接渲染行程确认卡，支持填写审批备注并点击 **「批准并提交订单」/「驳回申请」**，通过 `POST /api/chat/resume` 从 Checkpoint 原地恢复执行并按幂等键落库。
- **「知识库与安全治理中心」（三合一管理台）**：
  - **顶部实时存储探针条**：直读 `GET /api/health/ready`，实时展示 PostgreSQL 文档/父子块数、Milvus 向量实体数、BM25 倒排块数与 Redis 在线状态；
  - **文档与零窗口权限治理 Tab**：支持查看任意文档的 **Parent-Child 父子分块与表格表头保护抽屉**，支持在线修改可见范围/版本/废止状态（后台自动执行 `sync_pending` 零窗口期数据库 + Milvus 子块镜像同步）；
  - **混合检索实验室（RAG Playground）Tab**：内置中英法规、SEC 财报、旧版历史追溯与库外拒答一键实测；
  - **检索安全审计台 Tab**：实时展示 PII 脱敏查询与跨部门越权拦截证据。

---

## 5 分钟快速启动

### 1. 启动生产级三库容器（PostgreSQL 16 + Redis 7.4 + Milvus 2.6）

```bash
docker compose up -d postgres redis milvus
```

### 2. 安装后端环境并将 20 份真实法规与 SEC 财报 PDF 写入双库

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 如需重新拉取 20 份公开法律法规与 FinanceBench SEC 财报 PDF（仓库已内置可跳过）
# .venv/bin/python backend/scripts/fetch_real_docs.py

# 将员工/薪酬种子数据与 20 份真实文档（1,019 个父子块 + 384 维双语向量）写入 PostgreSQL 与 Milvus 2.6
.venv/bin/python backend/scripts/ingest_real_docs.py --target default

# 运行 24 题真实文档混合检索、历史版本隔离与四级 ACL 零泄露评测
.venv/bin/python backend/scripts/eval_real_docs.py
```

### 3. 配置模型密钥（可选）并启动前后端

```bash
cp backend/.env.example backend/.env
cp frontend/.env.example frontend/.env
```

- 在 `backend/.env` 中填入聊天模型密钥（支持 `DEEPSEEK_API_KEY`、`ANTHROPIC_API_KEY` 或 `OPENAI_API_KEY`；即使暂不填密钥，检索实验室、薪酬/人事结构化查询、商旅审批闭环与离线评测亦可完整运行）。
- Embedding 默认采用 `EMBEDDING_PROVIDER=auto`（无云端 Embedding Key 时自动启用本地多语种 FastEmbed ONNX 模型直写 Milvus 2.6）。

```bash
# 终端 1：启动 FastAPI 后端（默认 http://localhost:8000）
make dev-backend

# 终端 2：启动 Vue 3 前端工作台（默认 http://localhost:5173）
cd frontend && npm install && npm run dev
```

---

## 内置体验账号与现场演示脚本

所有内置账号默认密码均为：`RuiRui123!`

| 角色 | 用户名 | 姓名 | 部门 | 权限范围说明 |
| :--- | :--- | :--- | :--- | :--- |
| **HR 管理员** | `wang.hr` | 王静 | `HR` | 可访问知识库治理中心、父子块抽检、安全审计台、全量薪酬与 `private` 法规 |
| **知识库管理员** | `chen.kb` | 陈楠 | `IT` | 可管理所属部门知识库、执行权限版本治理与查看检索安全审计日志 |
| **部门经理** | `zhang.min` | 张敏 | `Finance` | 可检索 `Finance` 部门 SEC 财报 PDF，查看本人及直属下属薪酬/人事信息 |
| **普通员工** | `li.wei` | 李伟 | `Finance` | 仅可查本人薪酬/年假与 `public` + `Finance` 部门文档（查 HR 私有文档会被 ACL 拦截并记入审计台） |
| **普通员工** | `zhao.qin` | 赵琴 | `HR` | 仅可查本人薪酬/年假与 `public` + `HR` 部门文档 |

### 推荐 4 步核心演示路径
1. **演示两阶段混合检索与父子块回填**：登录 `wang.hr`，在工作台点击快捷卡片 *「《劳动法》第四十七条和解除劳动合同的经济补偿标准是怎么规定的？」*，回答完成后点击气泡下方的 **「检索链路透视」**，对比命中子块与完整父条款。
2. **演示商旅差标硬校验与 LangGraph `interrupt()` 人工审批**：点击快捷卡片 *「按公司差旅标准，下周二帮我预订上海到深圳的经济舱，1位乘客，确认后再下单。」*，在弹出的 **商旅行程确认单** 中填写备注并点击 **「批准并提交订单」**，观察状态机从 Checkpoint 恢复并生成幂等订单号（再试发送 *「帮我订上海到深圳的头等舱」* 可观察普通员工被确定性差标规则直接拦截）。
3. **演示父子表格表头保护与零窗口权限收紧**：进入左侧 **「知识库与安全治理」**，点击任意文档的 **「查看父子块」** 或 **「权限与版本」**；在 **「混合检索实验室」** 一键测试英文 SEC 财报、2016 旧版《网络安全法》历史追溯与“火星星际差旅餐补”库外拒答。
4. **演示跨部门越权拦截与 PII 脱敏审计**：切换 `li.wei` 检索私有《公司法》或携带手机号提问，再切回 `wang.hr` 打开 **「检索安全审计台」**，可看到手机号已自动脱敏为 `***********` 且目标文档出现在红色 **ACL 前置拦截** 列中。

---

## 自动化测试与 CI 门禁

仓库已配置 `.github/workflows/ci.yml`，每次提交自动执行全栈门禁：

```bash
# 1. 运行后端全量单元与集成测试（覆盖真 BM25、父子表格分块、ACL 零窗口治理、审计落库、HITL 恢复等 350+ 用例）
cd backend && ../.venv/bin/python -m pytest tests -q

# 2. 运行前端组件与 SSE 流式协议测试 + TypeScript / Vite 生产构建校验
cd frontend && npm test -- --run && npm run build
```
