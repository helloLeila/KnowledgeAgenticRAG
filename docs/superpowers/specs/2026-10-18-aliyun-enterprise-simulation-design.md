# 阿里云企业内网业务模拟：剩余功能技术设计

日期：2026-10-18。版本：v2，设计草案，尚未批准实施。

## 一. 结论、边界与核心决策

### （一） 用户已确认的边界

- 实际部署在阿里云 Linux 云服务器上，通过公网登录。
- “模拟内网”指企业组织、部门、项目、角色与内部业务的应用层模拟，不代表客户端已经接入 VPC/VPN。
- 首版单机可恢复，允许短暂停机，必须具备备份、恢复演练和版本回滚。
- 目标达到生产部署标准；样例业务可以保留，但样例模式与真实接入模式必须显式区分。

### （二） 本版推荐的技术决策

| 决策 | 推荐实现 | 选择依据与边界 |
| --- | --- | --- |
| 应用形态 | 模块化单体 API + 独立 worker，Docker Compose 部署 | 复用现有代码，分离交互请求与解析/索引负载；不增加微服务网络事务 |
| 向量存储适配 | 原生 pymilvus MilvusClient，外层保留 LangChain Retriever 适配接口 | 当前封装已有 ORM alias 和建表问题；schema、过滤、upsert、删除及迁移由同一适配层负责 |
| 混合检索 | 同一集合的 dense 向量 + Milvus 原生 BM25 稀疏字段 | 两路共享 scalar ACL，避免当前本地关键词路径与 dense 路径分离 |
| 重排 | 独立 Reranker 接口，首选百炼 gte-rerank-v2 API | 沿用现有外部模型部署方式，首版不在云主机上额外部署重排模型；区域、权限及真实调用必须验证 |
| 持久任务 | PostgreSQL 任务表 + 租约领取；Redis 仅作通知与限流 | 任务状态与业务记录同事务提交，Redis 故障不会丢唯一任务记录 |
| 一致性 | PostgreSQL 权威元数据 + Milvus 派生索引 + 读取时复核 | 不把 PostgreSQL 提交与 Milvus 写入描述为跨系统原子事务 |
| 多 agent | LangGraph Supervisor + 有界任务 DAG + 专家子图 | 专家有独立工具集合、任务状态和输出契约；并行、汇总及恢复由受控运行时实现 |
| 会话恢复 | PostgreSQL checkpoint + 持久 run/task/event | checkpoint 管流程位置；业务任务/工具操作表管副作用，两者职责分开 |

备选路线：继续叠加 langchain-milvus 封装可以减少短期改动，但会延续 schema/生命周期的边界问题；另增 Elasticsearch 可实现独立全文检索，但增加一个需要同步和维护的索引系统。首版采用表中路线。

### （三） 必须先关闭的 P0

- 禁止启动时清空员工和薪酬数据：当前 core/database.py 的样例初始化含 DELETE，业务服务初始化会调用。
- 修复 current_user/user 字段错位；敏感节点在身份缺失时拒绝执行。
- 修复 ACL 的宽泛 OR 与历史版本条件优先级；未知可见范围默认拒绝。
- 同一 user/session 的所有权检查前移到图执行前；不得直接将客户端 session_id 当成全局 checkpoint 身份。
- 禁止默认凭据及真实模式向样例库/样例订单静默回退。

## 二. 阿里云部署与网络边界

### （一） 入口与容器网络

| 流向 | 允许条件 | 具体控制 |
| --- | --- | --- |
| 浏览器 → Nginx | 公网 HTTPS | 443 对外开放，登录/接口限流；80 只用于 HTTPS 跳转，证书更新不要求额外开放业务接口 |
| 运维 → SSH | 管理员可信来源 | 安全组限制来源，独立于应用的公网登录策略 |
| Nginx → API | edge 容器网络 | 仅代理发布宿主机业务端口；API 不直接 ports 映射 |
| API/worker → 数据服务 | data 容器网络 | PostgreSQL、Redis、Milvus、etcd、MinIO 无公网映射 |
| worker → 解析子进程 | 受限本地执行 | 无外网、固定输入目录、CPU/内存/超时限制；解析进程不获得模型/数据库密钥 |
| API/worker → 外部模型 | 通过供应商适配器出站 | DeepSeek、DashScope、获准联网搜索；调用日志只保存供应商、模型、用量与错误分类 |

Compose 同机 bridge 私网与阿里云 VPC 是不同边界；单机容器之间的访问限制必须在 Compose 网络和端口发布层实现。安全组再限制宿主机的公网及 VPC 入口，不依赖其中一层代替另一层。
edge/data 分网不阻断 API 必需的外部模型出站；解析子进程单独隔离网络。受信代理覆盖转发头，API 只信任配置的代理来源，避免客户端伪造 X-Forwarded-For 影响审计/限流。

### （二） 同源身份与模拟数据

- 前端与 /api 同源，CORS 默认仅允许正式域名。
- 首版建议单企业组织，提供员工、经理、HR、知识管理员角色和项目成员关系。
- 生产运行配置与业务数据模式分别设置：APP_ENV=production 可配 BUSINESS_MODE=simulation；模拟数据通过一次性显式命令创建，不能随服务重启覆盖。
- 模拟业务返回 provider=simulation 和相应状态；真实接口失败不能返回模拟成功。
- 密钥由部署时注入；开发 dotenv 与生产配置来源分开，生产环境变量优先；镜像构建上下文排除 .env、上传文件和数据目录。

## 三. 代码责任边界与接口

以下为建议新增模块，不表示这些文件已经存在或本轮已实现。

| 模块 | 责任 | 主要接口 |
| --- | --- | --- |
| core/settings、db/session | 配置校验、连接池、事务边界 | load_settings、unit_of_work |
| auth/repository、session_service | 用户、刷新会话、禁用与撤销 | authenticate、rotate_refresh、revoke_family |
| authorization/policy | 单一授权模型与编译 | resolve_policy、can_read、compile_milvus_filter |
| knowledge/ingestion | 版本接入和任务创建 | submit_version、retry_ingestion |
| knowledge/parser | 原文件到带位置文本块 | parse → ParsedBlock[] |
| knowledge/chunker | 标题/表格边界与 token 分块 | chunk → ChunkRecord[] |
| vectorstore/milvus_repository | schema、写入、检索与集合迁移 | upsert_chunks、search_dense、search_bm25、delete_versions |
| rag/pipeline | 检索、授权复核、融合、重排、上下文预算 | retrieve → RetrievalResult |
| rag/answer_verifier | 主张与证据绑定、答案发布控制 | verify → VerifiedAnswer |
| jobs/repository、worker | 持久任务、租约、心跳与恢复 | claim、heartbeat、complete、requeue_expired |
| agents/supervisor、runtime | 任务计划、DAG 校验、专家执行、汇总 | plan、validate_plan、execute_ready_tasks |
| runs/event_repository | run、事件与断线重连 | append_event、list_events_after |

依赖方向：API → 应用服务 → 领域契约/仓储接口 → PostgreSQL/Milvus/模型适配器。授权模块不依赖模型；Milvus 适配器不决定业务权限；前端不执行服务端授权。

## 四. 数据模型、约束与事务

### （一） 持久化模型

| 表 | 核心字段 | 必须的约束/索引 |
| --- | --- | --- |
| users | id、org_id、username、password_hash、role、department_id、status、auth_version | UNIQUE(org_id, username)；状态和权限版本服务端校验 |
| project_members | project_id、user_id、role | UNIQUE(project_id, user_id) |
| refresh_sessions | id、user_id、family_id、token_hash、expires_at、consumed_at、revoked_at | token_hash 唯一；family_id 索引；只保存哈希 |
| documents | id、org_id、owner_id、scope、department_id、current_version_id、acl_revision、deleted_at | org/scope/department 索引；授权修改递增 acl_revision |
| document_projects | doc_id、project_id | UNIQUE(doc_id, project_id) |
| document_versions | id、doc_id、version_no、checksum、object_key、state、effective_at、expires_at、parser_revision | UNIQUE(doc_id, version_no)；文档内并发创建版本需锁定/序列化 |
| chunks | id、version_id、ordinal、content_hash、text_ref、page_spans、section_path、token_count、chunker_revision | UNIQUE(version_id, ordinal)；id 由版本、序号及分块版本确定 |
| index_generations | id、collection_name、embedding_fingerprint、schema_revision、analyzer_revision、state、applied_revision | collection 唯一；索引世代单独追踪 |
| jobs | id、kind、resource_id、dedupe_key、state、attempt、lease_owner、lease_until、fencing_token、next_run_at | dedupe_key 唯一；(state,next_run_at) 可领取任务索引 |
| tool_operations | id、run_id、task_id、provider、idempotency_key、args_hash、confirmation_id、state、provider_ref | provider/idempotency_key 唯一；相同 key 不允许不同 args_hash |
| sessions/runs/agent_tasks | owner_id、session_id、run_id、plan_revision、task_id、depends_on、state、result_ref、budget | session 所有权；任务在 plan_revision 内唯一 |
| run_events | run_id、seq、type、payload_ref、created_at | PRIMARY KEY(run_id,seq)；seq 在写入事务中分配 |
| audit_events | actor_id、action、resource_ids、decision、policy_revision、request_id、created_at | request_id、时间索引；不存无关敏感全文 |

时间统一用 UTC timestamptz；展示转换为 Asia/Shanghai。金额使用 NUMERIC，禁止二进制浮点成为薪酬金额的权威类型。
数据库迁移使用 Alembic，迁移、演示 seed 和运行时连接是三个独立入口。现有 requirements 中尚未安装 Alembic 和 PostgreSQL checkpointer 依赖，需要在执行阶段增加并锁定兼容版本。

### （二） 版本发布的跨系统一致性

1. 上传保存到隔离临时对象，计算 SHA-256、限制文件大小并验证类型；采用随机对象键，原始文件名只作显示字段。
2. 一个 PostgreSQL 事务创建待接入版本和 job；事务提交后才视为接入请求已受理。Redis 通知失败由 worker 轮询补偿。
3. worker 按固定 parser/chunker/embedding 指纹生成不可变产物；向 Milvus 使用稳定主键 upsert。
4. 验证行数、版本标识、向量维度以及可检索性；记录索引写入结果。
5. PostgreSQL 事务校验 job 的 fencing_token 和文档修订号，切换 documents.current_version_id，版本进入 active；不依赖 Milvus 写入和 PG 同时提交。
6. 向量已写但 PG 未发布时，读取端按 PG current_version_id 丢弃未发布结果；重试仍写同一逻辑 chunk。
7. 删除和收紧权限先提交权威元数据；读取端立即遵循新状态，Milvus 删除或镜像更新失败只产生待清理派生数据。

原文件已保存但事务失败会产生孤立对象，由带最小保留期的 GC 清理；不能在上传失败处理里误删另一已发布版本共用的内容对象。
并发更新采用 revision 比较或行锁；旧任务无权发布到更新后的文档状态。

## 五. 统一授权与并发撤权

### （一） 策略语义

策略对象包含 principal_id、org_id、role_capabilities、department_ids、project_ids、auth_version、query_time、history_mode。
public scope 表示同企业已登录用户可读；它不等于匿名互联网可读。

```text
allowed = same_org
          AND not_deleted
          AND version_and_effectivity_allowed
          AND (
              capability_allows_document_read
              OR scope_public
              OR (scope_department AND department_matches)
              OR (scope_project AND project_membership_matches)
              OR (scope_private AND owner_matches)
          )
```

knowledge_admin 可管理本组织知识目录；hr_admin 的员工/薪酬范围与知识库权限分别定义，避免一个 HR 角色隐含授予所有私有知识访问权。需要读取他人 private 文档时使用显式 capability，并记录审计。
history_mode 只放宽版本/状态规则，不扩大身份权限。有效期用明确的时间比较；未知字段、未知 scope、空身份均拒绝。
SQL 条件参数化；Milvus 过滤由受控的结构化策略编译并转义，禁止拼接用户提供的任意过滤字符串。

### （二） 读取链路与缓存

- dense 与 BM25 使用同一权限谓词做检索前过滤；字段位于同一 schema 顶层。
- 候选返回后，批量读取 PG 的当前版本、删除标记和权限 revision，再做最终资格过滤，然后才能调用外部重排/生成模型。
- 答案发布前再次验证相关文档 acl_revision 和用户 auth_version；变化则丢弃受影响草稿并重新计算，最多一次。
- 定义撤权边界：撤权提交后开始授权的上下文构建、答案发布与下载必须按新权限拒绝；已经交付客户端或已发送外部供应商的内容无法撤回。
- 不向用户区分“存在但没权限”与“完全不存在”的具体文档信息；管理员审计中可以记录实际原因。
- 答案缓存首版默认关闭；若开启，key 必须包含身份/授权版本、索引世代、模型与提示词版本。缓存命中仍校验引用访问权。
- 文档下载通过鉴权 API 或短时签名 URL；索引和对象存储地址不直接对外暴露。

验收包含：先获得检索结果，再在模型调用/答案发布前撤权；批量删文档；历史版本访问；跨 session_id 重放；project_members 变更；缓存命中后的权限变化。

## 六. 文档解析、分块与内容定位

- 支持文本 PDF、DOCX、TXT、Markdown；解析器输出 ParsedBlock(text, page_no, block_no, heading_path, table_id, offsets)。扫描 PDF 未启用 OCR 时返回 needs_ocr，不能以空文本成功入库。
- 当前把所有页拼成一段后把 chunk_index 当 page_num 的做法需要替换；chunk 保存真实 page_spans，跨页时记录多个页码。
- 普通正文按标题路径分组，建议 512 token 目标、128 overlap、768 硬上限；这里 token 是显式版本化的计数器，不声称等于 DeepSeek 的计费 tokenizer。
- 先按段落/句子边界切，再用 token 硬上限兜底；不把标题和正文任意分离。
- 表格按表头+行组切分，重复必要表头，保存表格位置；合同条款保持编号与所属章节；不能用“文件类型是 PDF”决定所有切分行为。
- 精确编号、日期、金额保留原始表示，同时建立可检索的规范化表示；原文与规范化文本分字段保存。
- 每个 chunk 保存 text_hash、parser_revision、chunker_revision 与源版本；引用读取时校验映射，不只显示前 180 字。
- 解析在隔离子进程执行，文档宏和外部资源加载不启用；限制压缩展开尺寸、页数、解析时间与产物大小。

首版建议上传上限 20 MiB、解析超时 120 秒、单 worker 解析并发 1，均为待压测修订的初始配置，不是当前已具备能力。

## 七. Milvus schema、双路检索与集合迁移

### （一） 集合契约

推荐集合名 knowledge_<schema_revision>_<generation>；alias knowledge_active 指向当前世代。向量物理主键使用 index_row_id，业务 chunk_id 保持稳定。

| 字段 | 类型/作用 |
| --- | --- |
| index_row_id | VARCHAR primary key，hash(generation,chunk_id)；auto_id=False |
| chunk_id/doc_id/version_id/org_id | VARCHAR，定位权威记录与过滤 |
| content | VARCHAR，开启 analyzer，作为 BM25 输入 |
| dense | FLOAT_VECTOR；维度由真实 Embedding 结果与配置共同校验 |
| sparse | SPARSE_FLOAT_VECTOR；BM25 function 输出 |
| visibility_scope/department_id/owner_user_id | 显式 scalar 字段 |
| project_ids | ARRAY<VARCHAR>，成员条件由策略编译器生成 |
| acl_revision/index_state | 权限镜像版本与索引状态 |
| effective_from_ms/expires_at_ms | INT64 毫秒时间；无过期使用明确约定值 |
| extra | JSON，存展示和追踪字段，不承担未声明的 ACL scalar 字段 |

Embedding fingerprint 至少包含供应商、模型、维度和归一化策略；analyzer/chunker 版本同样进入世代信息，改变后不原地混用。
保留现有 HNSW/COSINE 作为 dense 起点：M=16、efConstruction=200；ef 至少覆盖请求候选规模，按 profile 调整并实测。
sparse 使用 BM25 与 SPARSE_INVERTED_INDEX；content → sparse function 在建集合时定义。
中文使用 jieba tokenizer 并结合 lowercase 等规则验证混合文本；对 HR-2026-001、MiniMax-M2.7 等编号/英文混排建立分词回归样本，不盲目套用停用词过滤器。

### （二） 检索、融合与重排

以下是初始实验配置，执行阶段用评估集选择最终值：

| profile | dense 候选 | BM25 候选 | RRF 后送重排 | 最终上下文 |
| --- | --- | --- | --- | --- |
| faq_low_cost | 20 | 20 | 20 | ≤5 chunks |
| standard | 40 | 40 | 50 | ≤6 chunks |
| high_recall | 80 | 80 | 80 | ≤8 chunks |

- 原问句保留；查询规范化只处理可证明等价的变换；精确编号走保留规则。
- 两路候选通过相同 ACL、版本资格复核后，按 chunk_id 融合：rrf_score=sum(weight/(60+rank))。
- dense_score、bm25_score、rrf_score、rerank_score 分字段保留；禁止把原始 score 再排序覆盖 RRF。
- 重排收到原始问题与获准文本，返回 rank 与独立相关性分数；gte-rerank-v2 通过独立 RERANK_* 配置接入，不假设现有 Embedding Key 已有该模型权限。
- 重排服务超时则保留 RRF 次序并记录 rerank_skipped；不能伪造 rerank_score。严格要求重排的 profile 返回依赖错误。
- PostgreSQL 复核剔除旧版本/撤权候选造成不足时，有界扩大候选并重试一次，仍不足则返回实际证据。不能只按“命中不足 3 条”判定无法回答。
- 上下文按 token 总预算、来源多样性和版本一致性打包；同一条款跨 chunk 可合并，正文保留明确 citation_id。

### （三） 低召回恢复与索引切换

- 单请求 RetrievalContext 持有 profile、retry_count、budget 与 trace；不修改缓存单例上的 profile。
- 首次低覆盖时先扩大候选一次；必要时进行一次受编号保护的模型改写。是否采用 HyDE 由请求预算、领域和评估结果决定。
- HyDE 生成文本只用作召回输入，不能作为答案证据；最终证据必须来自真实获准文档。
- internal 查询未命中不自动把原始企业问题发给 Bocha；只有明确需要公开资料的任务进入联网专家。
- 重建时创建新集合并回填，记录 PG 变更 revision；回填后重放变更，短暂暂停索引发布，追平并校验后切换 alias。
- 启动中的请求携带已解析的 generation；旧集合保留到相关请求结束及回滚窗口过期。
- alias 与 PG 世代指针不假装跨系统原子提交：持久化切换意图，使用单个切换执行者，崩溃后比对实际 alias 和已验证集合并完成或回退。
- 旧集合回滚前必须确认它已追平发布和权限变更，否则只能回滚应用代码或先补齐索引。

## 八. 持久任务、租约与工具副作用

### （一） worker 协议

状态：queued → running → succeeded；可重试失败 → retry_wait → running；不可重试 → failed；执行前取消 → cancelled。

```text
BEGIN
  领取到期 queued/retry_wait 任务：FOR UPDATE SKIP LOCKED
  更新 state=running、attempt+=1、fencing_token+=1、lease_owner、lease_until
COMMIT
事务之外执行耗时工作；定时续租
完成时 UPDATE ... WHERE lease_owner 匹配 AND fencing_token 匹配
```

建议初始租约 120 秒、心跳 30 秒、最多 3 次总尝试；具体超时按任务类型配置。耗时外部调用不持有 PG 行锁。
重试只针对超时、限流及暂时性服务故障；类型错误、权限错误和非法 schema 不盲重试。
超时旧 worker 不能提交最终状态，但 fencing_token 也不会自动约束 Milvus/外部供应商。向量产物使用不可变内容指纹及稳定键，避免不同尝试互相覆盖不等价数据；外部写操作使用独立操作协议。
投递语义明确为至少一次；幂等写入及唯一约束消除重复业务效果，不声称分布式 exactly-once。

### （二） 商旅操作协议

- prepare 只生成结构化方案、报价摘要、参数哈希与过期时间；确认绑定 user、run、args_hash 和 confirmation_id。
- confirm 后重新授权并检查方案是否过期，创建唯一 tool_operation。
- 供应商支持幂等键时发送稳定 idempotency_key；超时后用供应商查询接口对账。
- 供应商不支持幂等且结果未知时进入 unknown，需要人工核对；不能直接再次创建订单。
- 模拟供应商实现相同协议并返回 simulation 状态，前端明确显示模拟；真实供应商配置缺失时实际预订入口关闭。

## 九. 多 agent 的执行语义

### （一） 专家及工具范围

| 专家 | 可调用能力 | 明确禁止 |
| --- | --- | --- |
| KnowledgeAgent | 受授权 RAG、具体版本引用 | 扩大 ACL、把假设文档当依据 |
| BusinessAgent | 参数化员工/薪酬/假期查询，受限商旅 prepare | 任意 SQL、直接跳过确认下单 |
| ResearchAgent | 公共检索和经过校验的页面抓取 | 把内部上下文拼入公开搜索；访问云 metadata/私网地址 |
| WriterAgent | 汇总已获准事实，按引用起草 | 凭空补齐业务金额、日期及政策 |

每个专家是有独立状态、工具白名单和退出条件的子图。短问题走单专家快路径，复合任务才生成 DAG；不强制每次串行调用所有专家。
网页与文档内容作为数据处理，不能覆盖 system/tool policy。Research 抓取限制重定向次数和响应大小，并在每次重定向/DNS 解析后重新检查目的地址。

### （二） 计划与结果契约

```text
PlanTask:
  task_id, agent_kind, input_ref, depends_on[], required,
  output_schema, allowed_tool_ids[], timeout_ms, token_budget, max_steps
AgentResult:
  task_id, status, result_ref, citation_ids[], error_code,
  attempt, input_hash, model_revision, prompt_revision, usage
```

Supervisor 输出后先做 Pydantic 校验、无环检查、依赖存在性、工具授权交集及预算校验。任意工具调用还要在服务端重新授权。
首版建议 max_tasks=6、parallelism=3、每专家最多 4 次工具步、计划重做最多 1 次；外部调用与整轮预算通过 BudgetLedger 预留，完成后结算，避免并行分支各自用满总预算。
依赖全部成功的任务才进入 ready；非必需任务失败允许汇总部分结果；必需任务失败返回 blocked/failed，不把结果拼成完整成功。
并行结果按 task_id 写入独立记录并幂等合并，不由多个子图无约束地覆盖同一个 final_answer 字段。
确认前任务停在 waiting_confirmation；恢复时重新验证身份、权限、输入哈希和方案有效期。

### （三） 持久化与代表性验收

- LangGraph 使用 PostgreSQL checkpointer，内部 thread_id 从已鉴权的 owner/session/run 派生；数据库唯一约束保证归属，不能仅靠字符串命名实现授权。
- 同一会话一次仅允许一个 active run；重复请求使用幂等键复用，其他并发轮次排队或明确返回冲突。
- checkpoint 保存可序列化状态和 result_ref，不保存活动 streamer、连接池或可执行 Python 对象。
- 恢复可能从节点开头重新执行，因此非确定性调用及副作用必须隔离成受持久任务/操作表管理的步骤。
- 端到端用例：“查差旅制度、查询本人剩余假期，再生成出差申请草稿”。知识和业务专家并行，Writer 依赖两者结果；普通员工不能借任务规划查询他人工资。
- 故障用例：专家超时、Supervisor 非法 JSON/循环依赖、模型要求非法工具、确认后参数变化、checkpoint 后进程退出、任务重复交付。

## 十. 可信回答、SSE 与 API 契约

### （一） 有依据回答的发布门槛

- 生成输出为带 citation_id 的 claim 列表；验证器检查引用存在、版本有效、权限有效、关键数字/日期一致及未支持主张。
- 规则校验负责结构与金额/日期约束，语义支持判断使用受限 verifier；验证器不被当成“证明零幻觉”的工具。
- 缺证据的主张删除或请求澄清；最多一次受限重写，仍失败则返回部分支持/信息不足。
- 企业知识、薪酬及个人信息先验证再发布答案段落；不能等 token 全部发给用户后才做检查。
- 这会增加首段正文延迟。前端持续展示真实阶段进度；已缓冲的验证结果按片段交付，不标称为模型实时 token。
- 普通无内部事实的写作可以实时流式输出，但其状态明确属于未经事实验证的草稿。

### （二） 新接口与兼容迁移

| 接口 | 请求/返回 | 关键行为 |
| --- | --- | --- |
| POST /api/v2/knowledge/documents | 文件+scope/department/project；202 返回 doc_id/version_id/job_id | Idempotency-Key；角色授权；异步接入 |
| GET /api/v2/jobs/{id} | state/progress/error_code/retryable | 校验任务资源权限 |
| POST /api/v2/knowledge/search | query/profile/history_mode；返回 evidence/trace_summary | 普通用户不返回被拒文档和完整候选内部 trace |
| GET /api/v2/knowledge/chunks/{id} | 获准原文与位置 | 按当前权限复核版本访问 |
| POST /api/v2/sessions/{id}/runs | query+idempotency_key；202 返回 run_id | 会话所有权，active run 并发控制 |
| GET /api/v2/runs/{id}/events | SSE，支持 Last-Event-ID | 重连只读事件，不重新启动 run |
| POST /api/v2/runs/{id}/cancel | 取消请求 | 已提交外部副作用不虚报已撤销 |
| POST /api/v2/runs/{id}/confirmations/{id} | 确认绑定参数 | 同源 CSRF、防重放、重新授权 |

旧 /api 路由按阶段提供适配；前后端同时迁移完成后移除旧入口，不能让 legacy 路径绕过新授权。业务 query 不放在 GET URL，避免进入代理访问日志。
统一错误体包含 code、request_id、retryable、message；内部堆栈和供应商响应不直接发给客户端。

### （三） 事件与背压

事件类型：run_started、task_started、task_progress、task_succeeded、task_failed、answer_delta、citation、waiting_confirmation、run_completed、run_failed、run_cancelled。
事件有 run_id、递增 seq、task_id、timestamp 和 schema_version；同一 run 只有一个终态。HTTP 流结束与 run 完成是两个状态。
持久化阶段/答案片段事件后再推送，重连按 seq 重放，前端幂等消费。token 采用小批量片段，不逐字符写数据库。
连接队列有上限，慢消费者触发暂停或断连并使用游标恢复；不能保留当前无界 asyncio.Queue。
建议心跳 15 秒、代理 read timeout 120 秒且关闭 SSE buffering；后台事件保留期与聊天数据清理规则分开。
客户端断开只结束订阅；明确 cancel 才停止可取消的 run。关闭浏览器不能隐式取消已确认的后台预订任务。

## 十一. 认证、生产配置与业务可观测性

- 数据库本地账号、管理员受控创建、禁用、改密；访问令牌短期有效，刷新令牌 HttpOnly/Secure/SameSite Cookie，刷新/退出接口检查 CSRF 和 Origin。
- 刷新令牌按 family 轮换，在行锁事务中只消费一次；旧令牌重放撤销 family，客户端串行刷新避免并发竞争。
- 单机首版每次受保护请求校验用户状态/auth_version；账号禁用与撤权不等待长寿命 JWT 自然过期。
- 指标包括外部模型并发/限流/费用、run 和任务状态、队列年龄、租约过期、解析耗时、索引滞后、ACL 复核淘汰数、检索后端、重排跳过、证据拒答和 SSE 重连。
- request_id → run_id → task_id → tool_operation_id 可贯通追踪；日志不记录 Key、令牌、数据库连接串及无关敏感全文。
- liveness 只反映进程存活；readiness 检查 schema 版本、PG、任务领取能力和本路由必需依赖。联网搜索故障可以只关闭相关能力，PG 故障不能伪装成全站可用。
- 首版建议 active chat run 上限 5、全局外部模型并发 4、索引任务并发 1，超限明确排队或 429，并返回 Retry-After。参数经目标服务器压测调整。

## 十二. 测试分层与初始验收目标

以下数值是建议的发布门槛，尚未测得，不代表当前性能。

| 层次 | 验证方法 | 发布条件 |
| --- | --- | --- |
| 数据保护 | 非样例业务数据下重复初始化、迁移与重启 | 数据不被 seed/DELETE 覆盖；迁移显式执行 |
| 策略正确性 | 参数化角色/部门/project/private/history/effective 组合；随机策略对比 PG 与本地判定 | 授权语义一致；未知输入拒绝 |
| Milvus 集成 | 实际服务下 schema、analyzer、dense/BM25、upsert/delete、alias 切换 | 禁止用 mock 冒充真实集成；断开服务可观察到降级/失败 |
| 并发与一致性 | 权限变更插入检索/生成之间；删除与任务发布交错；过期 worker 恢复 | 未发布版本不进入答案，过期 worker 不能发布，撤权遵循定义的发布边界 |
| 副作用 | 同 key 并发、外部成功后本地超时、未知结果对账 | 无重复预订；未知结果不会盲重试 |
| 多 agent | DAG、并行合并、非法工具、预算竞争、恢复、取消 | 非法计划不执行；总预算不超约束；部分失败状态准确 |
| 前端 | 登录刷新、任务恢复、SSE 去重、来源定位、权限变化、模拟/真实标签 | 无重复消息、错误完成标记及跨用户内容 |

RAG 评估集建议 200 条：120 条可回答（覆盖编号、表格、历史和普通制度）、40 条信息不足、40 条权限边界；分层切分 120 条调参与 80 条独立保留集。
初始目标：可回答问题 Recall@20≥0.90、MRR@10≥0.80、人工抽检引用支持率≥0.95；信息不足问题适当拒答率≥0.95；权限用例泄露数为 0。保留集各类样本量小，报告分母和置信区间，不能只报百分比。
权限零泄露是测试验收条件，不是从有限样本推导出的普遍保证。注入攻击与越权测试单列，不混入普通召回均值。
性能实验在目标服务器进行：5 个并发对话加 1 个文档接入任务，持续至少 30 分钟；记录无排队阶段和排队阶段的延迟、错误、内存及 CPU。
首版建议受理/状态事件 P95≤1 秒；纯本地检索阶段（Milvus+RRF+PG 复核）P95≤500 毫秒，排除远程 Embedding/Rerank。完整回答延迟、首个已验证片段延迟及费用分别记录，不混为首 token 指标。
资源不足时先缩小并发和索引候选；未测量机器配置前不宣称满足该门槛，也不擅自选购云资源。

## 十三. 迁移、备份、恢复与回滚

- JSON 文档目录和聊天历史先做只读导入及一致性报告；旧用户 ID 和文档 ID 建映射，原文件路径迁成对象键，禁止直接搬用开发机绝对路径。
- 导入使用唯一约束保证重跑幂等，保存源快照/hash；迁移窗口暂停写入、核对数量和样本引用，再切换数据源。旧文件保留为回退材料。
- 演示用户导入与真实账号初始化分开，不沿用公开示例密码；模拟薪酬与真实导入使用不同数据集标识。
- 建议 RPO≤24 小时、RTO≤4 小时仍是待审阅目标。异机备份包含 PG 一致快照、原文件、迁移版本、索引世代与模型指纹；密钥单独受控托管。
- 单机首版允许短暂停写：暂停接入/业务写操作，等待在途发布完成，导出一致备份清单，再恢复写入。可用性窗口计入运维记录。
- 只保存同一云主机的数据卷或快照不能替代异机恢复材料。备份复制完成后验证 hash、清单和可读性，记录完整性检查结果。
- 恢复流程：基础设施 → 数据库迁移/恢复 → 原文件 → 索引恢复或重建 → checkpoint/任务核对 → 样本访问 → 开放入口。
- 任务恢复先处理 lease 和 unknown 外部操作，不能自动重放全部 running 预订。
- 首次上线前在干净环境执行恢复演练；Embedding 重建时间与费用计入 RTO，无法满足则保留可恢复的索引备份。
- 发布固定镜像版本和迁移版本；兼容性检查后滚动到维护窗口；回滚分别覆盖代码、schema 和索引世代，禁止把回滚等同于 git reset。

## 十四. 可执行的阶段拆分

| 阶段 | 核心工程产物 | 必过的关键用例 |
| --- | --- | --- |
| T0 基线与数据保护 | 测试夹具、启动/seed 拆分、现有失败修复、配置分层 | 测试不写开发数据，重复启动不重置业务记录 |
| T1 身份与领域数据 | Alembic、用户/会话/项目模型、所有权校验、策略契约 | 禁用与刷新重放、session 隔离、策略真值表 |
| T2 接入与持久任务 | 文档/版本/chunk/job 仓储、解析分块、lease/fencing、迁移导入 | 重复上传、worker 崩溃、旧执行者返回、删除与发布交错 |
| T3 Milvus 原生适配 | 显式 schema、BM25 analyzer、dense、幂等索引、世代切换 | 真实 dense/BM25 与过滤，维度变更、重建追平、切换故障 |
| T4 RAG 与答案发布 | 查询上下文、RRF、重排适配、HyDE、引用、verifier、评估脚本 | RRF 不被覆盖、1 条充分证据可回答、撤权、无证据拒答 |
| T5 多 agent 执行 | Supervisor、专家子图、PlanTask/AgentResult、预算账本、工具操作表 | 并行 DAG、非法工具、预算竞争、未知订单、确认恢复 |
| T6 持久 run 与前端 | PG checkpointer、run_events、v2 API、SSE 游标、任务/引用/管理 UI | 断线重连不重跑、事件去重、同 session 并发、慢消费者 |
| T7 阿里云部署 | 生产 Compose、Nginx、TLS、私网端口、依赖检查、监控、备份脚本 | 公网能登录，数据服务无法公网直连，部署不读开发 .env |
| T8 发布验收 | 评估报告、负载/故障/恢复报告、发布和回滚手册 | 目标环境真实端到端、备份恢复、数据/索引兼容回滚 |

依赖主线：T0→T1→T2→T3→T4→T5→T6→T8；T7 的配置可以在 T1 设计批准后准备，在最终部署时与 T6 汇合。
每阶段单独形成设计、逐文件计划和可审阅变更；先做 T0/T1，避免边修权限边扩大模型工具能力。
本轮仅修订设计文档，没有安装新依赖、修改业务代码、连接阿里云主机或更改云资源。

## 十五. 证据、技术依据与待确认输入

### （一） 已读取的本地证据

- core/database.py、services/business_db_service.py：启动样例数据初始化与 SQLite 回退。
- nodes/knowledge_rag_node.py、agents/office_assistant_graph.py、services/chat_service.py：用户字段、内存 checkpoint 和全局 session_id。
- services/knowledge_ingestion_service.py：parser 未初始化、页码/分块位置与新旧路径。
- vectorstore/milvus_client.py、services/rerank_service.py：向量适配、升档、融合与旧 score 排序。
- core/streaming.py：无界队列、事件没有持久 seq；chat_service.py 中异常后仍发送 done。
- requirements.txt 和本地包探测：现有 pymilvus/langgraph/dashscope 可用；Alembic、PostgreSQL checkpointer 尚未安装。

### （二） 官方依据

- [阿里云 ECS 安全组规则](https://www.alibabacloud.com/help/en/ecs/user-guide/security-group-rules)：安全组对公网/内网入出站规则的作用；本设计据此区分宿主机与容器边界。
- [Milvus 2.6 全文检索](https://milvus.io/docs/zh/v2.6.x/full-text-search.md)：BM25 function、文本 analyzer 与 sparse 字段。
- [Milvus analyzer 选择](https://milvus.io/docs/zh/choose-the-right-analyzer-for-your-use-case.md)：中文 tokenizer、过滤规则与场景验证。
- [百炼 gte-rerank-v2](https://docs.bailian.console.aliyun.com/zh/model-studio/gte-rerank-v2)：外部文本相关性重排模型；实际区域/账号权限仍需集成检查。
- [PostgreSQL 16 SELECT](https://www.postgresql.org/docs/16/sql-select.html)：FOR UPDATE SKIP LOCKED 适用于队列式消费者；不把跳过锁定视图用于普通一致性查询。
- [LangGraph 官方图 API 文档源码](https://github.com/langchain-ai/docs/blob/main/src/oss/langgraph/graph-api.mdx)：恢复可能从节点开头重执行，需自行处理幂等副作用。

### （三） 仍需确认的业务输入

- 云服务器 CPU、内存、磁盘/带宽，当前是否已有 Docker；本轮不推定配置足够运行所有组件。
- 目标员工数量、同时对话数、文档数量/页数及最大文件，用于修订初始资源和性能门槛。
- 首版单组织、本地账号、管理员与 HR 的 private 文档能力边界。
- RPO/RTO、备份保留与异机目的地；模型/搜索/重排接口的实际区域与可用权限。

这些未知项不阻止完成 T0 的独立设计；在对应子项目进入实现或发布验收前必须成为明确配置或验收参数。
本版不把待确认的技术提议、阈值和部署资源描述为已经实现或已经被用户批准。
