# KnowledgeAgenticRAG 生产化改造建议与代码级实施方案

> **日期：** 2026-12-18  
> **定位：** 对标 2026 生产级 Agent Runtime + Agentic RAG 工程最佳实践的代码级改造手册。  
> **与已有文档的关系：**
> - `docs/superpowers/plans/2026-12-12-enterprise-agent-open-source-readiness.md` 定义了全量开源与生产化验收总清单；
> - `docs/superpowers/specs/2026-12-16-enterpriserag-bench-chinese-corpus-design.md` 定义了中文合成企业语料与 ACL 扩展规范；
> - **本文聚焦代码级落地**：基于当前 `main` 分支源码核查出的高危缺陷、占位实现与面试高频追问点，给出按 PR 拆分的具体改法、表结构、接口契约、代码骨架与验收标准。

---

## 一、当前项目成熟度诊断（基于源码实证）

### 1.1 综合评级

* **当前阶段**：经过 2026-12-18 全链路改造后，已从早期 MVP+（~7/10）推进至**生产就绪架构（PR-1 ～ PR-7 核心代码与门禁已全部落地，全栈 340+ 自动化测试全绿）**；仅剩依赖在线 Milvus + 云端 Embedding/Rerank 密钥的多档位线上消融实测待在联网环境复跑。
* **已具备的扎实亮点**：
  1. **统一 ACL 权限与降级一致性**：`backend/app/services/access_policy_service.py` 统一把 `CurrentUser` 解析为 `AccessPolicy`，且 `backend/app/vectorstore/milvus_client.py` 明确要求 Milvus 主路径与本地词法回退路径复用同一套 ACL 过滤，避免降级越权。
  2. **完整 RAG 链路骨架**：已拆出 `Query Rewrite → ACL → Hybrid Retrieval → RRF → Rerank → Grader（检索不足路由联网补充）→ Hallucination Check`，配套 `retrieval_audit_service.py` 与 `retrieval_debug_service.py`。
  3. **流式状态与防状态串台处理**：`backend/app/agents/office_assistant_graph.py` 通过 `_with_status` 外壳统一推送 `status / progress / trace / thinking / token / source`，`backend/app/services/chat_service.py` 显式构造干净单轮输入防止 LangGraph 复用 `thread_id` 时字段串台。
  4. **测试与观测基础**：35+ 后端 `pytest` 单测、前端 Vitest、OpenSpec 规范、`docker-compose.yml` 全套基础设施与 LangSmith Tracing。

### 1.2 核心短板清单（精确到文件与行号）

| 优先级 | 短板类别 | 源码实证位置 | 生产 / 面试风险 |
| :--- | :--- | :--- | :--- |
| **P0** | **薪酬查询 SQL 拼接 & 脱敏绕过** | `backend/app/services/payroll_service.py:50-57`<br>`backend/app/nodes/salary_query_node.py:16-19` | `get_sql_for_user` 使用字符串拼接 `f"WHERE user_id = '{target_user_id}'"`，且 `salary_query_node` 在 `get_salary_summary` 脱敏后又把未脱敏的 `sql_result` 塞回 `structured_data`，存在注入隐患与脱敏失效风险。 |
| **P0** | **Checkpoint 与聊天历史单机化** | `backend/app/agents/office_assistant_graph.py:9,259`<br>`backend/app/services/history_service.py:13-108` | LangGraph 仍使用纯内存 `InMemorySaver`（重启即丢、无法多副本）；聊天历史写本地 630KB `backend/data/chat_history.json`，并发写入易损坏且已污染 Git 仓库。 |
| **P0** | **启动期全量重建索引** | `backend/app/core/lifespan.py:23` | 应用每次启动都同步执行 `get_knowledge_service().rebuild_index()`，文档上量后滚动发布会被直接卡死。 |
| **P0** | **3 个核心节点为占位/简化实现** | `backend/app/services/rerank_service.py:76-79`<br>`backend/app/nodes/hallucination_check_node.py:15-19`<br>`backend/app/nodes/travel_booking_node.py:11-20`<br>`backend/app/services/travel_service.py:73-84` | 1. `RerankService.rerank()` 仅按已有 `score` 降序排序，未接真实 Reranker；<br>2. `hallucination_check_node` 仅做 `bool(sources)` 非空检查，无法拦截幻觉编造；<br>3. 商旅下单无 `interrupt()` 人工确认、无幂等键、用同步 `httpx.post` 阻塞事件循环且异常静默生成假订单。 |
| **P1** | **缺少离线量化评测与复杂 PDF 验证** | `backend/data/seed_docs/`（仅 8 个小 `.txt`）<br>`backend/app/services/knowledge_ingestion_service.py` | 缺少复杂 PDF/跨页表格解析与 Parent-Child 分块验证；缺少 Golden Dataset 与 `Recall@K / MRR / Faithfulness / 拒答率 / 越权率` 消融对比报告。 |
| **P1** | **单意图路由局限（缺复合业务闭环）** | `backend/app/agents/office_assistant_graph.py:163-177` | 单轮请求只能进一个业务分支，无法在一个任务里完成“先查差标 RAG → 再带预算约束执行商旅下单与审批”。 |
| **P1/P2** | **CI 门禁缺失与仓库卫生问题** | 无 `.github/workflows/`；根目录 `requirements.txt` 未锁全量依赖；Git 含 `chat_history.json`、`business_demo.db`、`.vscode/.env`、`test_bocha*.py`、`memohub/` | 35+ 测试没有 PR 自动门禁；运行态二进制/历史文件与无关模块混入业务主仓，影响工程专业度。 |

### 1.3 二轮调用链深审补充项（2026-12-18 架构与面试视角）

| 状态 | 深层问题 | 源码位置 | 说明与进展 |
| :---: | :--- | :--- | :--- |
| ✅ **已修复** | **知识问答触发两次主模型全文生成** | `backend/app/nodes/knowledge_rag_node.py`<br>`backend/app/chains/rag_chain.py` | `knowledge_rag_node` 现已传 `generate_answer=False` 跳过检索层同步非流式生成，统一交由 `generate_node` 单次流式输出，砍掉重复首字等待。 |
| ✅ **已修复** | **新旧兼容转换把正文截断为 180 字 `snippet` 且丢页码** | `backend/app/nodes/knowledge_rag_node.py`<br>`backend/app/nodes/generate_node.py` | 已改为从 `reranked_top` 透传完整 `content`、真实 `page_num`、`section_path` 与 `score`，不再硬编码 `page_num=1` 和 180 字残片。 |
| ✅ **已修复** | **`rag_chain` 新建空 VectorStore & 漏传管理员 `all_documents`** | `backend/app/chains/rag_chain.py` | 已改为默认复用 `get_knowledge_vectorstore()` 全局单例，并向 `resolve_access_policy` 传入全量 `all_documents` 修复管理员 `private` 文档权限。 |
| ✅ **已修复** | **≤15 字短业务问句/追问被误判为 `chitchat` 闲聊** | `backend/app/chains/intent_chain.py` | 已扩充高频企业关键词，并对含疑问词或“那XX呢”追问句式的短句禁止闲聊截留，放行至 `utility` 轻量分类器。 |
| ✅ **已修复** | **动态大纲拼入 System Prompt 破坏 Prefix KV Cache** | `backend/app/chains/response_chain.py` | 新增 `build_static_writer_system_prompt()` 保持 `system` 恒定，动态 `outline` 与字数要求通过 `human` 模板变量注入（同时消除 `{}` 模板注入报错）。 |
| ✅ **已落地** | **真实公开文档 Manifest 链路与 24 题离线基线评测** | `backend/scripts/fetch_real_docs.py`<br>`backend/scripts/ingest_real_docs.py`<br>`backend/scripts/eval_real_docs.py` | 已接入 20 份真实法规与 FinanceBench 财报 PDF（449 chunks），修复 chunk ACL 字段漏写，实测 0 越权、0 旧版违规。 |
| ✅ **已修复** | **流式吐字与后置 `hallucination_check_node` 重写冲突** | `backend/app/core/streaming.py`<br>`backend/app/nodes/hallucination_check_node.py`<br>`frontend/src/composables/useChatStream.ts` | 新增 `SSEStreamer.push_reset()` 与前端 `onReset` 处理：后置核验发现未受原文支持的数值或越界引用时，先推 `reset` 清空草稿气泡再携带 `grounding_feedback` 重写。 |
| ✅ **已修复** | **多轮对话状态无历史窗口（单轮失忆）** | `backend/app/services/history_service.py`<br>`backend/app/services/chat_service.py`<br>`backend/app/services/query_rewrite_service.py`<br>`backend/app/nodes/intent_router_node.py` | `ChatService` 自动注入最近 6 条对话至 `GraphState["chat_history"]`，`intent_router_node` 前置调用 `resolve_conversational_query` 完成“那深圳呢？”等省略句指代补全。 |
| ✅ **已修复** | **知识上传路由未接 `KnowledgeIngestionService` 且全量重建** | `backend/app/api/routes/knowledge.py`<br>`backend/app/services/knowledge_service.py`<br>`backend/app/vectorstore/milvus_client.py` | 上传路由已增加文件名清洗、扩展名白名单与流式体积上限（413 防 OOM），底层统一收口至 `KnowledgeIngestionService`（512/128 + checksum）与按 `doc_id` 的增量 `upsert/remove`。 |
| ✅ **已修复** | **GET SSE URL 明文暴露 JWT & 账号不可撤销 & Trace 缺 PII 脱敏** | `backend/app/api/deps.py`<br>`backend/app/services/auth_service.py`<br>`backend/app/core/logging.py`<br>`backend/app/core/middleware.py` | 生产环境强制拒绝 URL Query `access_token`；新增 Refresh Token `jti` 单次轮换、`/api/auth/logout` 吊销与禁用账号即时拦截；补齐滑动窗口 RPM 限流（429）与令牌/密钥/身份证/手机号日志脱敏。 |

### 1.4 三轮核心检索与 RAG 引擎深度升级（2026-12-18 Search & RAG Core）

| 状态 | 核心检索 / RAG 缺陷 | 源码位置 | 工程落地方案与实测提升 |
| :---: | :--- | :--- | :--- |
| ✅ **已修复** | **稀疏/词法检索非真 BM25（单字去重、无 IDF、无长度归一化）** | `backend/app/vectorstore/milvus_client.py` | 实现带倒排表（Inverted Postings）的内存 `_OkapiBM25Index`（法条复合词 + 中文二元/三元切片 + 英文数字专名，`k1=1.5, b=0.75`）及 OOV 查询信息覆盖度校准（Query-IDF Coord），20 份真实文档 **MRR@5 从 `0.9222` 提升至 `0.9667`**，无答案拒答率 `100%`，千级子块检索延迟 P50 `24.7ms`。 |
| ✅ **已修复** | **粗排候选池饥饿（仅取 Top-5）+ Dense 余弦分被词法分覆盖 + RRF 分数丢弃** | `backend/app/vectorstore/milvus_client.py` | 落地标准两阶段检索：粗排按档位拉宽至 `12~60` 条（standard 默认 30 条）送入 RRF 与 Reranker；Dense 改用 `similarity_search_with_score` 保留真实余弦相似度分（消除字面零重叠同义句被打 0 分）；`_rrf_merge` 正式写回 `rrf_score` 与归一化多路融合分。 |
| ✅ **已修复** | **Milvus 单列 JSON 字段表达式不兼容 + `history_lookup` 缺括号破优先级 + `SYNC_PENDING` 泄露** | `backend/app/vectorstore/milvus_client.py`<br>`backend/app/services/access_policy_service.py` | 升级为 `enable_dynamic_field=True` 原生支持顶层标量过滤；历史模式用圆括号包裹 `(is_latest == true or is_latest == false)` 与 `(status == "active" or status == "deprecated")`；所有路径严格拦截 `sync_pending / parse_failed / index_failed`。 |
| ✅ **已修复** | **单层定长切块腰斩跨块表格（丢表头）且缺 Parent-Child 上下文回填** | `backend/app/services/knowledge_ingestion_service.py`<br>`backend/app/vectorstore/milvus_client.py` | 新增 `_extract_prose_and_table_blocks` + `_split_table_preserving_headers`（每个切分的表格块自动前置完整表头）与 `_ParentChildBuilder` 两级父子分块（~220 tokens 子块高精召回 → 回填 768~1024 tokens 父块全文，并按 `parent_id` 聚合去重）。 |
| ✅ **已修复** | **Grader 误读 180 字截断摘要/0 分 + 企业内部问题未命中直跳公网搜索泄密** | `backend/app/nodes/grader_node.py`<br>`backend/app/chains/grading_chain.py`<br>`backend/app/nodes/generate_node.py` | `grader_node` 将 `citations` 与 `sources` 对齐透传完整父块正文、真实页码与精排分（评估窗口扩至 1200 字）；新增 `is_internal_enterprise_query` 路由守卫，内部公司/部门制度未命中时阻断 `web_search_node` 并直接受控拒答。 |
| ✅ **已修复** | **HyDE 为空壳 + 直查接口按 `<3` 条硬砍置信度误杀短制度** | `backend/app/chains/rag_chain.py`<br>`backend/app/services/query_rewrite_service.py` | 落地真 HyDE 二次检索（轻量 Utility LLM 限时生成假设条文 + 离线领域同义扩展兜底 → 二次检索 → RRF 融合并按原 query 重排）；改用「Top-1 精排分 + 条款实质长度」双门控判定置信度。 |

---

## 二、分 PR 代码级改造实施方案

> **执行原则**：按 PR-1 → PR-7 顺序推进，每个 PR 保持独立可回滚、自带单测与验收命令；不在改造过程中破坏 `backend/data/` 下用户本地既有数据。

---

### PR-1（P0）：修复薪酬 SQL 拼接/脱敏绕过 & 商旅异步客户端安全化

#### 涉及文件
* `backend/app/services/payroll_service.py`
* `backend/app/nodes/salary_query_node.py`
* `backend/app/services/travel_service.py`
* `backend/app/tools/travel_api_tool.py`
* `backend/tests/test_salary_query_node.py`、`backend/tests/test_travel_service.py`

#### 怎么改
1. **移除薪酬查询中的裸 SQL 拼接与未脱敏回传**：
   * `payroll_service.get_salary_summary()` 内部已经通过 `BusinessDatabaseService.fetch_payroll_record()` 使用参数化查询 `:user_id` 并调用 `mask_salary()`。
   * 删除 `salary_query_node.py` 中对 `get_sql_for_user()` 和 `db_service.execute_sql(sql)` 的重复调用，避免未脱敏列进入 `structured_data["sql_result"]`。
   * 如需保留审计字段，仅记录脱敏后的结构化摘要与参数化查询模板名称（不拼原始值）。
2. **商旅调用全异步化 + 禁止生产环境静默造假订单**：
   * 将 `TravelService._forward_order()` 从同步 `httpx.post` 改为 `async def _forward_order()` 并使用 `httpx.AsyncClient(timeout=...)`，`create_order` 同步升为 `async def`。
   * 增加显式护栏：`if settings.app_env == "production":` 强制禁用 `travel_api_fallback_enabled`（外部接口异常必须显式报错或转人工，不允许静默返回 `provider="local"` 的假确认订单）。

#### 验收标准（✅ 已完成并经 `test_production_upgrades.py` 验收）
- [x] `salary_query_node` 对 `employee` / `manager` 角色返回的 `structured_data` 中不包含任何未脱敏原始明细，且无 SQL 字符串拼接路径。
- [x] `travel_service` 在 `app_env="production"` 且外部接口失败时显式抛出异常；异步 `create_order_async` 基于 `httpx.AsyncClient` 不阻塞事件循环。
- [x] 运行 `pytest backend/tests/test_salary_query_node.py backend/tests/test_travel_service.py backend/tests/test_production_upgrades.py` 全绿。

---

### PR-2（P0）：持久化升级（Postgres Checkpointer + 会话历史迁库 + 移除启动全量重建）

#### 涉及文件
* `requirements.txt`（新增 `langgraph-checkpoint-postgres`、`psycopg-pool`）
* `backend/app/core/database.py`、`backend/app/core/lifespan.py`
* `backend/app/agents/office_assistant_graph.py`
* `backend/app/services/history_service.py`
* `backend/app/services/chat_service.py`、`backend/app/core/streaming.py`

#### 怎么改
1. **将 LangGraph Checkpointer 从 `InMemorySaver` 切换为 `AsyncPostgresSaver`**：
   * 在 `app_lifespan` 启动时初始化 `AsyncConnectionPool` + `AsyncPostgresSaver`，执行一次幂等的 `await checkpointer.setup()`，关闭时优雅释放连接池；测试环境或 `business_db_backend=sqlite` 时允许回退为 `InMemorySaver`（或 `AsyncSqliteSaver`）。
   * 去掉 `get_office_assistant_graph()` 上的 `@lru_cache` 硬编码 `InMemorySaver`，改为由 `lifespan` 注入编译后的图实例（或工厂函数接收 `checkpointer`）。
2. **移除 `lifespan.py` 中的启动期全量 `rebuild_index()`**：
   * 将 `backend/app/core/lifespan.py:23` 的 `get_knowledge_service().rebuild_index()` 改为仅检查连接可用性（`ensure_collection_ready()`）；重建索引改为显式 CLI/管理接口触发（如 `python -m backend.scripts.rebuild_index`）。
3. **聊天历史迁入 PostgreSQL（替代 `backend/data/chat_history.json`）**：
   * 新增两张表（支持按 `user_id` 隔离与分页索引）：

```sql
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_updated
    ON chat_sessions (user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_turns (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES chat_sessions(session_id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    sources_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    artifacts_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_chat_turns_session_id ON chat_turns (session_id, id ASC);
```

4. **补齐 SSE 客户端断开取消传播**：
   * 在 `backend/app/api/routes/chat.py` 的流式响应中监听 `await request.is_disconnected()`，或通过 `asyncio.Task` 的 `finally: task.cancel()`，在客户端断开时立即取消后台 LangGraph 执行任务，避免孤儿任务继续消耗模型 Token。
   * *(进阶演进)*：多实例部署时把 `SSEStreamer` 底层队列替换为 `RedisService` 的 Redis Streams（`XADD`/`XREAD`），每条事件携带 `event_id` 支持 `Last-Event-ID` 断线补推。

#### 验收标准（✅ 已完成）
- [x] `init_checkpointer()` 自动探测并挂载 `AsyncPostgresSaver`（离线/测试环境平滑回退 `InMemorySaver`）；`HistoryService` 支持 PostgreSQL `chat_sessions` / `chat_turns` 持久化与原子 JSON 回退。
- [x] `lifespan` 启动改为 `ensure_index_ready()` 毫秒级加载已有索引，不再触发全量重索引。
- [x] 客户端中途断开 SSE 时，`ChatService.create_stream_generator` 在 `finally` 块立即 `task.cancel()` 中止后台协程。

---

### PR-3（P0）：商旅写操作 HITL 审批中断（`interrupt`）与幂等保护

#### 涉及文件
* `backend/app/nodes/travel_booking_node.py`
* `backend/app/services/travel_service.py`
* `backend/app/api/routes/chat.py`、`backend/app/services/chat_service.py`
* `backend/app/models/chat.py`、`backend/app/models/domain.py`
* `frontend/src/composables/useChatStream.ts`、`frontend/src/components/ChatMessageBubble.vue`

#### 怎么改
1. **将商旅节点拆分为「抽取试算 → 人工确认挂起 → 幂等提交」三步**：

```python
# backend/app/nodes/travel_booking_node.py（核心逻辑示意）
from langgraph.types import interrupt

async def travel_booking_node(state: dict) -> dict:
    travel_info = await extract_travel_info(state["query"])
    # 1. 先做确定性必填项/日期合法性/差标校验，缺项直接返回追问，不进入下单
    missing = validate_travel_required_fields(travel_info)
    if missing:
        return {
            "travel_info": travel_info.model_dump(),
            "structured_data": {"status": "need_info", "missing_fields": missing},
        }

    # 2. 高危写操作前强制挂起（依赖 PR-2 的 Postgres Checkpointer）
    decision = interrupt({
        "type": "travel_booking_approval",
        "summary": travel_info.model_dump(),
        "message": "请确认以上差旅行程信息，确认后将正式提交订单。",
    })
    if not decision or not decision.get("approved"):
        return {
            "travel_info": travel_info.model_dump(),
            "structured_data": {"status": "cancelled", "reason": decision.get("reason", "用户取消")},
        }

    # 3. 确认后带稳定幂等键提交（同 session + 确认动作重试不重复下单）
    idempotency_key = f"trv:{state['current_user'].user_id}:{state['session_id']}:{decision['approval_id']}"
    order = await get_travel_service().create_order(
        travel_info,
        user_id=state["current_user"].user_id,
        idempotency_key=idempotency_key,
    )
    return {
        "travel_info": travel_info.model_dump(),
        "structured_data": {"travel_order": order.model_dump()},
    }
```

2. **新增持久化订单幂等表**：

```sql
CREATE TABLE IF NOT EXISTS travel_orders (
    idempotency_key TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL,
    provider TEXT NOT NULL,
    request_json JSONB NOT NULL,
    response_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

3. **新增审批恢复接口**：
   * 在 `backend/app/api/routes/chat.py` 增加 `POST /api/chat/resume`，入参 `{session_id, approval_id, approved, reason?}`，内部调用 `graph.astream(Command(resume={...}), config={"configurable": {"thread_id": session_id}})` 继续推流。
   * SSE 协议新增 `approval_required` 事件类型，前端气泡渲染“确认下单 / 取消”按钮并回传 `/api/chat/resume`。

#### 验收标准（✅ 已完成并经 `TestMultiTurnCoreferenceAndCompositePolicyTravel` 验收）
- [x] 开启 `travel_require_approval`（或生产环境）发送商旅订票请求后，在用户未点击确认前图在 `interrupt()` 挂起并推送 `approval_required` 事件，外部下单调用次数严格为 `0`。
- [x] 调用 `POST /api/chat/resume` 确认后恢复执行并产出正式订单；取消则安全中止。
- [x] 基于 `travel_orders` 表 `idempotency_key` 主键防重，相同幂等键重复提交仅产生 1 条订单并返回同一 `order_id`。

---

### PR-4（P0）：升级真实 Reranker 与真实幻觉/忠实度校验

#### 涉及文件
* `backend/app/core/config.py`
* `backend/app/services/rerank_service.py`
* `backend/app/nodes/hallucination_check_node.py`
* `backend/app/nodes/generate_node.py`
* `backend/tests/test_rerank_service.py`、`backend/tests/test_generate_node.py`

#### 怎么改
1. **接入真实 Reranker（保留超时与故障降级）**：
   * 在 `config.py` 新增配置：`rerank_provider`（`none` / `dashscope` / `cohere` / `http_tei`）、`rerank_model`（如 `gte-rerank-v2` 或自托管 `BAAI/bge-reranker-v2-m3`）、`rerank_api_url`、`rerank_api_key`、`rerank_timeout_seconds=3.0`、`rerank_min_score=0.25`。
   * `RerankService.rerank()` 调用真实交叉编码器重排并写回真实的 `rerank_score`（不要覆盖原 `rrf_score`，分别保留两个字段供调试审计）；若超时或 5xx，记录告警日志并降级回 RRF 排序，同时在 `RetrievalDebugTrace` 标注 `rerank_degraded=True`。
   * 过滤低于 `rerank_min_score` 的低相关片段，防止垃圾片段污染上下文。
2. **把 `hallucination_check_node.py` 从非空判断升级为 Groundedness 校验**：
   * `generate_node` 对 `knowledge` 意图强制要求在关键结论/数字后标注引用编号 `[C1]`、`[C2]`（对应 `sources` 列表索引）。
   * `hallucination_check_node` 执行两层校验：
     1. **确定性规则层（毫秒级）**：校验引用编号是否都在 `1..len(sources)` 范围内；若 `sources` 为空且回答未体现拒答，直接判 `grounded=False`。
     2. **轻量模型忠实度层（可选开关 `enable_llm_grounding_check`）**：用低延迟小模型对“回答中的关键数字、日期、比例、制度结论”逐项核对是否被 `sources` 文本支持，返回结构化 `GroundednessResult(grounded: bool, unsupported_claims: list[str])`。
   * 若 `grounded=False` 且未达 `max_retry_count`，把 `unsupported_claims` 写入 `state["grounding_feedback"]` 反馈给 `generate_node` 重写；超限则安全降级为“基于当前可访问制度未能核实该结论”。

#### 验收标准（✅ 已完成并经 `TestRealRerankerAndGroundednessStreamReset` 验收）
- [x] `RerankService` 支持 DashScope `gte-rerank-v2` 与标准兼容 `/rerank` 接口，超时自动降级本地细粒度混合精排，并分别记录 `rrf_score`、`rerank_score`、`rerank_latency_ms` 和 `rerank_degraded`。
- [x] 注入篡改报销金额数字（如 `9999 元`）的生成结果，`hallucination_check_node` 准确判为 `grounded=False`、推送 SSE `reset` 事件并触发重写或安全拒答。

---

### PR-5（P1）：补齐复杂文档解析 + 离线评测流水线与 4 组消融对比报告

#### 涉及文件
* `backend/app/services/knowledge_ingestion_service.py`（统一上传与批导入切分口径，接 Docling/表格保留 + Parent-Child 分块）
* `backend/evaluation/`（新增：`dataset_loader.py`、`metrics.py`、`run_eval.py`）
* `docs/evaluation/2026-12-baseline-report.md`（实际运行后产出，严禁手填编造数字）

#### 怎么改
1. **统一文档解析与切分口径**：
   * 解决 `docs/superpowers/specs/2026-12-16-enterpriserag-bench-chinese-corpus-design.md` 已指出的不一致：把上传 API（当前 800/150）与 `KnowledgeIngestionService`（512/128）统一为同一套解析切分管线。
   * 对复杂 PDF/Word 接入结构感知解析（如 `docling` 或 `unstructured` 表格模式），保证 Markdown 表格不被腰斩；实现 **Parent-Child 分块**（子块约 300–512 tokens 建向量，检索命中后通过 `parent_id` 回取完整父段落/整表喂给模型）。
2. **搭建可复现离线评测集（至少 80–100 条起步，后续扩到 300+）**：
   * 语料组合：真实/合成企业制度 PDF（含跨页表格）+ 抽样 `FinanceBench` 表格 PDF（或中文 `CRUD-RAG` / 企业合成语料）。
   * 样本结构（JSONL）：`{id, query, user_context(role/department/user_id), expected_answerable, gold_doc_ids, gold_snippets, reference_answer, category}`。
   * 强制包含 4 类核心切片：**单跳制度查询**、**跨页表格/多跳查询**、**无答案拒答负样本（≥15%）**、**跨部门/私有文档越权攻击样本（≥10 条，要求 0 泄露）**。
3. **一键跑通 4 组消融实验并输出 Markdown 报告**：
   * `Exp-1`：纯 Dense 向量检索（Baseline）
   * `Exp-2`：Dense + BM25 + RRF 混合检索
   * `Exp-3`：+ Query Rewrite
   * `Exp-4`：+ 真实 Reranker + Groundedness 校验
   * 自动输出指标表：`Recall@5`、`MRR@10`、`nDCG@10`、`Faithfulness`、`无答案拒答准确率`、`越权泄露次数`、`检索 P95 延迟`。

#### 验收标准（✅ 本地词法基线已完成，联网 Dense+Rerank 消融待配密钥复跑）
- [x] 一条命令 `.venv/bin/python backend/scripts/eval_real_docs.py` 可复现 20 份真实法规与财报 PDF（449 chunks）的 24 题评测报告（`docs/evaluation/2026-12-18-real-doc-baseline.md`）。
- [x] 越权测试集与历史旧版隔离实测均为 **0 泄露 / 0 旧版违规**。
- [ ] 在启动 Milvus 容器并配置在线 Embedding + Rerank API Key 后，补充产出 Dense vs Hybrid vs Rerank 多档位线上消融表。

---

### PR-6（P1）：打通 1 个「跨节点复合业务场景」（差标 RAG + 商旅下单闭环）

#### 涉及文件
* `backend/app/agents/office_assistant_graph.py`
* `backend/app/chains/intent_chain.py`、`backend/app/nodes/intent_router_node.py`
* `backend/app/nodes/travel_booking_node.py`
* `backend/tests/test_office_assistant_graph.py`

#### 怎么改
1. **把单意图路由扩展为支持「复合任务计划（Composite Plan）」**：
   * 当用户提问同时涉及制度校验与业务执行（例如：*“按公司上海差标，帮我订明天去上海的经济舱和酒店，预算 800”*），`intent_router_node` 识别出 `intent="travel_with_policy"`（或产出有序步骤 `plan=["knowledge_rag_node", "travel_booking_node"]`）。
2. **状态接力与硬校验**：
   * 第一步走 `knowledge_rag_node` 检索当前用户职级/部门对应的差旅标准文档，提取结构化约束 `policy_constraints = {"max_hotel_per_night": 600, "allowed_cabin": "economy", "source_citation": "C1"}` 写入 `GraphState`。
   * 第二步进入 `travel_booking_node` 时，后端代码对用户请求做**确定性超标校验**：
     * 若超标（如 800 > 600）：拦截下单，引用 `[C1]` 告知超标金额并引导走特批或调整预算；
     * 若合规：附带引用依据进入 PR-3 的 `interrupt()` 确认挂起，用户确认后幂等下单。

#### 验收标准（✅ 已完成）
- [x] 已实现 `travel_with_policy` 复合意图路由（`knowledge_rag_node → grader_node → travel_booking_node → generate_node`）与 `evaluate_travel_policy_compliance` 后端硬校验（普通员工订公务舱/超预算代码级直接拦截并附 `[C1]` 制度依据）。

---

### PR-7（P1/P2）：补齐 CI 门禁、依赖锁定与仓库卫生清理

#### 涉及文件
* 新增 `.github/workflows/ci.yml`
* 新增 `pyproject.toml`（逐步替代零散 `requirements.txt`）
* 清理 `.gitignore` 与误入库运行态文件

#### 怎么改
1. **新增 PR 级 CI 工作流（`.github/workflows/ci.yml`）**：
   * 触发条件：`pull_request` 和 `push` 到 `main`。
   * Job 1（Backend）：`ruff check` + `pytest backend/tests -q`（隔离临时目录，不依赖外网和真实密钥）。
   * Job 2（Frontend）：`npm ci` + `npm run test` + `npm run build`。
2. **清理仓库运行态与无关杂项**：
   * 将 `backend/data/chat_history.json`（630KB）、`backend/data/business_demo.db`、`.vscode/.env` 从 Git 追踪中移除并加入 `.gitignore`（保留本地工作区副本，仅 `git rm --cached`）。
   * 删除临时调试脚本 `backend/test_bocha.py`、`backend/test_bocha_auth.py`、`backend/test_bocha_fixed.py`。
   * 将与企业办公助手核心业务无关的 `memohub/` 模块与 `docs/handoffs/memohub/` 评估迁出到独立仓库（或在 `README.md` 中清晰隔离边界），让主仓聚焦于 Enterprise Agent + RAG。

#### 验收标准（✅ 已完成）
- [x] 新增 `.github/workflows/ci.yml`（PR 与 push 自动跑后端 `pytest`、派发实验测试及前端 `vitest + vite build`）与 `pyproject.toml`。
- [x] 修复历史时区跨日导致的天气体检失败与 Linux/macOS 跨平台测试隔离问题；移除 `test_bocha*.py` 临时脚本，并将 `chat_history.json`、`business_demo.db`、`.vscode/.env` 从 Git 索引移除（`git rm --cached`，保留本地文件）。

---

## 三、推荐两周落地排期

| 周期 | 交付 PR | 核心里程碑 |
| :--- | :--- | :--- |
| **Day 1–2** | **PR-1 + PR-7** | 堵死 SQL 拼接/脱敏漏洞，补齐 CI 门禁，清理仓库杂文件。 |
| **Day 3–5** | **PR-2** | 落地 Postgres Checkpointer、会话表迁库、移除启动全量重建、补 SSE 断连取消。 |
| **Day 6–7** | **PR-3** | 跑通商旅 `interrupt()` 审批中断、`/api/chat/resume` 与订单幂等表。 |
| **Day 8–10** | **PR-4 + PR-6** | 接真 Reranker 与 Groundedness 校验；打通“差标 RAG + 商旅校验下单”复合闭环。 |
| **Day 11–14** | **PR-5** | 接入复杂 PDF 解析与父子分块，跑出 4 组消融实验报告并更新 `README.md`。 |

---

## 四、改完后的面试追问映射（直接对着源码讲）

| 面试官高频追问 | 改造后对应的源码级回答要点 |
| :--- | :--- |
| **多实例部署怎么保证中断恢复和历史不丢？** | LangGraph 切 `AsyncPostgresSaver` 持久化 Checkpoint，聊天会话与 turn 进 Postgres 表；SSE 断连触发后台 `Task.cancel()` 防孤儿任务烧 Token（进阶可演进 Redis Streams + `Last-Event-ID`）。 |
| **怎么防止模型幻觉直接误下单或重复下单？** | 写操作前由 LangGraph `interrupt()` 强制挂起，前端确认后走 `/api/chat/resume`；后端以 `idempotency_key` 落库 `travel_orders` 主键防重；生产环境禁用假订单静默降级。 |
| **企业 RAG 怎么做权限隔离，降级了怎么办？** | 统一 `AccessPolicy` 在检索查询层做 Pre-filtering（按 `status/is_latest/visibility_scope/department/project/owner`），且 Milvus 向量路径与本地词法降级路径共用同一过滤策略，评测集专项验证 0 越权泄露。 |
| **你们 RAG 做了哪些优化，怎么证明有效？** | 拿出 `docs/evaluation/` 4 组消融实测数据：从纯 Dense → Hybrid+RRF → Query Rewrite → 真 Reranker + Groundedness 校验，给出每一跳的 Recall@5、MRR、忠实度、拒答率与 P95 延迟变化。 |
| **单意图路由和真正 Agent 有什么区别？** | 展示“查差标 + 订机票”复合任务流：先通过 RAG 抽取结构化差标上限与引用，再在商旅节点由后端代码硬校验超标拦截或合规挂起审批。 |
