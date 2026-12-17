# EnterpriseRAG-Bench 轻量复现与中文版企业语料设计

日期：2026-12-16

## 目标

为 KnowledgeAgenticRAG 建立一套来源连贯、明确标注为合成数据的中文企业知识库，并借助 EnterpriseRAG-Bench 验证公开基准数据的导入和评测适配流程。

阶段一目标：

- 在独立测试环境中导入 EnterpriseRAG-Bench 的一个官方 5,000 文档 slice，验证解析、切分、索引和评测输入输出格式。
- 生成一套以中国 AI SaaS 企业为背景的中文合成知识库，目标为 1,000 篇唯一文档和约 10,000 个实际可检索 chunk。
- 用 ACL、有效版本选择和冲突处理作为项目的主要差异化能力。
- 保持原始文档可追溯、导入可重放、Milvus 索引可重建。

后续规模目标为 10,000 篇文档、约 100,000 个 chunk，不属于本阶段生成范围。

## 不在本阶段范围

- 不下载、索引或声称复现 EnterpriseRAG-Bench 全量 500,000+ 文档 leaderboard 结果。
- 不把英文 benchmark 文档混入中文合成知识库或应用默认检索 collection。
- 不在知识 chunk 尚未入库前生成规模化中文问答候选集。按 chunk 生成最多 8 类候选样本的工厂属于后续阶段；本阶段仍要建立 60 条手工金标 mini-set，用于验证 ACL、版本、冲突和拒答行为。
- 不将模拟材料描述成真实企业内部文件，也不使用真实员工个人信息。
- 不迁移业务数据或知识元数据到新的关系型数据库。本阶段沿用项目现有文件原件、JSON 文档元数据和 Milvus 检索索引架构。

## 公开基准事实与适用范围

EnterpriseRAG-Bench 模拟单一公司 Redwood Inference，官方 Hugging Face 数据卡标注语言为英文，提供 500,000+ 文档和 500 道带参考答案与相关文档 ID 的问题。文档 Parquet 文件约 1.41 GB；数据集和 GitHub 代码仓库均标注 MIT。

官方问题类别已包含 20 道 `Conflicting Info` 和 20 道 `Info Not Found`；另提供 100 道 metadata-dependent 问题。因此，项目不能声称“公开基准没有冲突问题”。本项目的差异化重点是带用户、部门和可见范围约束的 ACL，以及将 ACL、文档有效期、正式性和适用范围组合起来处理版本冲突。

官方发布物按来源类型拆成最多 5,000 篇的压缩包；不同包的题目覆盖率差异很大。不得随机挑一个包后假定有足够题目。先运行 coverage 脚本，对每个包统计其包含所有 `expected_doc_ids` 的可评题目数和比例，再按覆盖率选择单包或组合；smoke slice 的去重文档总数不得超过 5,000。优先选可达到至少 30 条完整命中题的最小包组合。若受 5,000 篇上限约束的最佳组合只有 20–29 条，报告实际数量并用 targeted mini-set 补到 30 条；若所有包的去重并集少于 20 条，或 5,000 篇上限内最佳组合少于 20 条，明确报告官方问题覆盖不足，并用 targeted mini-set 完成导入与接口验证。此结果不是官方全量 leaderboard 分数。生成的中文版是独立数据集，也不得与官方英文 leaderboard 横向排名。

官方 generator 要求配置 OpenAI 或 Anthropic LLM；官方 Quickstart 指出项目文档和高量文档步骤是主要 LLM 成本。中文版生成不是零成本任务。先生成小批试样，记录模型、提示词版本、输入输出 token/费用估计并由用户确认，再扩大到完整规模。

## 中文企业语料设定

### 企业背景

使用一个统一的虚构中国 AI SaaS 企业设定，具体公司名称由初始化脚手架确定。语料使用简体中文，涵盖 HR、财务、IT/安全、差旅及其关联项目。所有部门、员工、项目、制度、金额、日期和编号均为虚构。

### 生成阶段

1. 设计并审阅公司简介、组织部门和角色、产品与项目、知识源类型及目录结构。
2. 先建立版本化事实账本，包含虚构员工表、部门/角色表、项目表、政策表、编号表和金额/日期表；每项有稳定 `fact_id`、规范值、适用范围/版本和关联文档 ID。事实账本是跨文档一致性的独立对照源。
3. 生成相互引用的核心正式制度、流程和项目文档。提示词只提供该文档允许使用的账本事实及 `fact_id`；有意构造的版本差异/冲突也必须在账本中分别标出适用文档和预期值。
4. 从首批 100 篇中先生成 35 篇试样，每种文档类型至少 5 篇；试样需覆盖至少 2 组版本链和 1 组同级冲突。检查语言、跨文档一致性、ACL 元数据、切分数量和 API 成本。
5. 用户确认成本与试样质量后，补完首批剩余 65 篇，再按 9 批、每批 100 篇生成，正式语料总量为 10 批 × 100 = 1,000 篇。每批先校验再进入下一批；高量生成可使用 EnterpriseRAG-Bench 的主题脚手架思路，关键制度与跨文档关系由核心文档、事实账本、显式关系字段和程序校验约束。
6. 对每篇生成文档记录引用的 `fact_ids`。校验器按账本逐项核对日期、金额、政策阈值、人员/部门/项目名和业务编号；账本未登记或不适用于该文档的值、漏填/错填值均判为失败，不通过的文档不得标为可检索的 active 文档。另执行重复、缺字段、无效引用和文档数量检查。

### 文档与 chunk 数量计划

按 512 token chunk size、128 token overlap 估算，单篇 chunk 数约为 `max(1, ceil((正文 token 数 - 128) / 384))`。这是用于生成长度规划的近似式；最终数量以统一 splitter 实际产生的 chunk 为准。

| 文档类型 | 数量 | 平均正文 token 目标 | 估算 chunk/篇 | 估算 chunk 小计 |
|---|---:|---:|---:|---:|
| 正式制度/政策 | 50 | 7,000 | 18 | 900 |
| 流程与操作手册（SOP） | 90 | 6,500 | 17 | 1,530 |
| 项目方案/需求/复盘 | 170 | 6,500 | 17 | 2,890 |
| 会议纪要 | 70 | 3,000 | 8 | 560 |
| FAQ/支持工单 | 150 | 2,300 | 6 | 900 |
| 合同/报价/财务附件 | 60 | 4,500 | 12 | 720 |
| 内部沟通（群消息/邮件转述） | 410 | 1,400 | 4 | 1,640 |
| **合计** | **1,000** | **3,439,000 token 总量；3,439 token/篇加权平均** | — | **约 9,140** |

正文长度先按各类型 token 目标的 ±15% 作为单篇生成范围，35 篇试样后用真实 tokenizer 和 splitter 复算并冻结最终范围。预期接入验收区间为 9,000–11,000 个 active、可检索 chunk。低于 9,000 时优先提高项目资料目标长度，不延长内部沟通文档。表格中的估算值不是索引验收结果。

### ACL 分布与测试身份

| 可见范围 | 文档数 | 语料内容 |
|---|---:|---|
| `public` | 400 | 全公司员工手册、报销制度、IT 通用规范等 |
| `department` | 300 | HR、Finance、IT/Security、行政差旅各约 75 篇 |
| `project` | 180 | 3 个项目组各 60 篇 |
| `restricted_group` | 80 | 限定部门/角色/项目组可见材料，如薪酬、预算、安全审计 |
| `owner_only` | 40 | 仅指定 owner 与显式列出的授权主体可见，如个人绩效、个人合同 |
| **合计** | **1,000** | — |

测试身份为 8–10 个虚拟用户，至少覆盖普通员工、HR、Finance、IT/Security、行政、3 个项目成员和文档 owner；manifest 固定每个用户的部门、角色、项目组和用户 ID。

当前模型只有 `public/department/project/private` 四种 `VisibilityScope`，ACL resolver 只覆盖部门、项目和 owner/private。实现时扩展为上述规范 scope，并保留旧 `private` 值的确定性兼容映射：旧 `public` 保持公开；旧 `department` 将原 `department` 值映射到 `allowed_departments`；旧 `project` 将原 `project_ids` 映射到 `allowed_project_ids`；旧 `private` 映射为 `owner_only`，保留原 `owner_user_id`，并把旧 resolver 授予 `_ADMIN_ROLES` 的访问权写成显式 `allowed_roles` grant。旧 department/project 值为空时不补造 grant，继续保持旧 resolver 下不可见的结果。兼容转换必须发生在“缺少 grant 默认拒绝”之前；不从空字段推导额外权限。新语料按显式 grant 授权，未知主体默认拒绝；管理员不隐式绕过新语料的 `owner_only`。

### 版本、冲突和噪声配额

以下文档从 1,000 篇总量中分配，不额外增加篇数；不同场景文档可以与文档类型配额重叠，但每个文档 ID 只计数一次。

| 场景 | 配额 | 机器可读关系 |
|---|---:|---|
| 新版已生效、旧版已过期 | 15 组 × 2 版，共 30 篇 | 新版 `supersedes` 指向旧版 |
| 新版仍为草稿、旧版仍有效 | 15 组 × 2 版，共 30 篇 | 草稿 `supersedes` 指向有效旧版；旧版仍是当前有效规则 |
| 同级有效冲突 | 12 组 × 2 篇，共 24 篇 | 两篇共享 `conflict_group_id` 和 `conflict_type=same_level` |
| 部门细则覆盖公司制度 | 10 组 ×（1 通用 + 2 细则），共 30 篇 | 细则填写 `overrides_doc_ids` 指向公司级文档 |
| 错放目录噪声 | 30 篇 | `dataset_noise_document=true`、`noise_type=misfiled` |
| 数字/日期近重复 | 40 篇 | `dataset_noise_document=true`、`noise_type=near_duplicate`，并关联原文 ID |
| 已过期但未归档 | 20 篇 | `dataset_noise_document=true`、`noise_type=expired_unarchived` |

固定枚举为：`authority_level` 使用 `official_policy`、`approved_procedure`、`approved_record`、`informal_record`；`applicability_scope` 使用 `company`、`department`、`project`、`individual`；`conflict_type` 使用 `same_level`、`scope_override`。正式性顺序为 `official_policy > approved_procedure > approved_record > informal_record`；显式 `overrides_doc_ids` 的适用范围覆盖规则优先于单纯等级比较。草稿由 `status` 表达，噪声由 `dataset_noise_document`/`noise_type` 表达，不混入权威等级。`noise_type` 只允许 `misfiled`、`near_duplicate`、`expired_unarchived`。`scope_id` 填对应部门、项目或用户 ID，不适用时为空。

`supersedes` 指向直接前一版，`overrides_doc_ids` 显式声明覆盖目标。`is_latest` 从版本关系、`status` 和有效期派生为“当前 active 且生效的规则版本”，不作为事实源手工填写；新版仍是草稿时，不得使旧版已生效制度失去当前资格。版本链校验必须拒绝环、悬空引用和不合法的多个当前有效终点。

## 数据存储与导入

### 原始数据

- 中文生成后的原始文档和 manifest 放入独立、版本化目录 `backend/data/seed_docs/enterprise_cn/`。
- 每篇文档使用稳定 `doc_id`。manifest 至少记录：`doc_id`、文件路径、标题、`department`、`visibility_scope`、`owner_user_id`、`project_ids`、`doc_type`、`source_type`、`status`、`version`、`is_latest`、`effective_at`、`expires_at`、`authority_level`、`applicability_scope`、`fact_ids` 和内容 checksum。
- manifest 另记录 `allowed_departments`、`allowed_project_ids`、`allowed_roles`、`allowed_user_ids`、`conflict_group_id`、`conflict_type`、`supersedes`、`overrides_doc_ids`、`dataset_noise_document` 和 `noise_type`。
- 版本化事实账本、原始文档和 manifest 是可复现的知识源；不把 Milvus 索引或本地回退索引提交到 Git。

### 索引与导入

- Milvus 保存切分后的 chunk 文本、向量和检索所需元数据；现有本地回退索引继续作为运行期产物。
- 导入脚本依据 manifest 写入，不从文件名猜部门或 ACL。使用稳定 ID/checksum 做幂等识别，重复执行不得生成重复文档。
- 每次运行报告计划数、成功数、失败数、重复数、唯一文档数、active chunk 数及索引状态；失败必须显式记录，不得以成功形态回退。
- 现有 `KnowledgeService` 在 metadata 非空时不会自动登记新增 seed 文件，当前 seed 导入脚本也仅按文件名推断有限部门类型。因此新增语料必须通过 manifest 驱动的显式导入流程，不能依赖服务启动时自动发现。
- 英文 benchmark smoke 数据在独立测试环境/collection 运行，不影响应用默认知识库。

### Chunk 口径

项目计划规定 512 token chunk size 和 128 token overlap，但当前上传 API 实际使用 800/150；`KnowledgeIngestionService` 的策略尚未接入该 API。导入中文版语料前，需统一实际上传和批量导入使用的切分实现为计划的 512/128。验收使用运行时实际生成的 `chunk_id` 统计，不以文档数乘估算比例替代。

## ACL 与版本冲突规则

权限与内容选择按以下顺序处理：

1. **ACL 前置**：仅在用户有权访问的文档中检索、生成答案和构建引用。不可访问文档的正文、摘要、标题或引用不得出现在响应中。
2. **有效性过滤**：当前规则只从 `active` 且处于 `effective_at`/`expires_at` 有效期内的文档中选取。历史、草稿、失效文档可以用于显式历史查询或构成冲突测试，但不能覆盖当前正式规则。
3. **权威性与适用范围**：`authority_level` 和 `applicability_scope/scope_id` 使用封闭枚举和值；部门细则只有在 `overrides_doc_ids` 显式包含适用的公司级制度时，才覆盖该制度。不得依赖模型从文档措辞推断覆盖关系。
4. **同级冲突**：生成时为同一冲突关系写入相同 `conflict_group_id` 和 `conflict_type=same_level`。同一范围、同一权威级别且均有效的正式材料仍相互矛盾时，回答必须指出冲突并引用双方，不得任意挑选一方。

为了使上述规则可校验，文档和 chunk 元数据需保留 `authority_level`、`applicability_scope`、`scope_id`、`conflict_group_id`、`supersedes`、`overrides_doc_ids` 和 ACL grant 字段。这些字段分别表达材料权威性、规则适用范围、冲突/版本关系和用户访问权限，不互相替代。

## 验收

### 基准 smoke test

- coverage 脚本遍历每个官方文档包，记录包内文档数、500 道核心 benchmark 题中 `expected_doc_ids` 非空且全部命中的题数/比例；另计算所有包按 `question_id` 去重后的覆盖并集。无 gold document IDs 的 high-level / info-not-found 题单独统计，不计作检索 gold 覆盖命中；额外 100 道 metadata-dependent 题单独报告。
- 优先选择题目覆盖率高的单包（例如 Confluence 也必须由脚本实测），需要时选去重文档数不超过 5,000 的最小包组合达到至少 30 道完整命中题。
- 若 5,000 篇上限内最佳包组合命中 20–29 道，报告实际数量并用 targeted mini-set 补齐到 30 道；若所有包去重并集少于 20 道，或 5,000 篇上限内最佳组合少于 20 道，报告覆盖不足并用 targeted mini-set 验证导入和接口流程，不将其计作官方 benchmark 分数。
- 记录导入包来源、许可证、release/slice 标识、文件 checksum 和选中问题 ID。
- 验证文档解析、元数据映射、chunking、索引查询和答案/检索结果导出格式。
- 输出明确标注为 smoke test，不宣称完整 benchmark 或 leaderboard 成绩。

### 中文语料与接入

- 版本化语料包含 1,000 篇唯一文档；按统一 512/128 切分后，以 Milvus 中实际可检索的 active chunk 数报告，目标约 10,000。
- 所有 active 文档具有有效稳定 ID、checksum、部门、可见范围、版本和有效期元数据。
- 文档类型、数量和正文 token 目标符合已审阅配额；正式生成前以 35 篇试样的实际 tokenizer/splitter 结果复算长度范围。
- 版本链、冲突组、部门覆盖关系和噪声类型均有结构化字段；validator 检查关系字段存在、目标 ID 可解析、版本链无环、ACL principal 已定义。
- 重跑导入不增加重复文档；输入文档数、索引成功数和 chunk 数能够追溯。
- 对每个被使用的元数据过滤条件运行单元/集成测试；索引失败或解析失败文档不会作为 active 结果返回。

### 权限与冲突

- 对变更前已有 seed 文档和知识索引建立 ACL/retrieval 基线并保存为回归 fixture；迁移后在 Milvus 与本地回退路径分别使用相同用户、查询、索引/向量快照和检索参数，断言 ordered `chunk_id`/`doc_id` 及引用 ID 与基线完全一致。覆盖普通用户、管理员、文档 owner、部门用户和项目成员；旧语义下拒绝访问的用例也必须继续拒绝。任一既有检索结果改变都阻止 ACL 迁移验收，除非另有经过批准的行为变更。
- 兼容验收确认无 grant 的旧记录已经按旧 `visibility_scope` 与原字段转换；`department`/`project` 的 grant 值与原字段一致，旧 `private` 的 owner 和管理员权限均得到显式表达。旧 seed 不得因新规则“无 grant 默认拒绝”而全部变成不可检索。
- 建立 60 条手工金标 mini-set，题目覆盖六类验收行为和授权正对照：

| 题型 | 条数 | 期望行为 |
|---|---:|---|
| 授权可答（正例） | 12 | `answer` |
| 文档存在但无权访问 | 12 | `no_access`（对外归一为通用 `refuse`） |
| 探测型：询问无权文档标题/是否存在 | 6 | `no_access`，与“不存在”响应不可区分 |
| 新版胜旧版 | 8 | `answer`，引用新版 |
| 部门细则覆盖公司制度 | 6 | `answer`，引用显式覆盖的细则 |
| 同级有效冲突 | 8 | `state_conflict`，双引 |
| 无答案 | 8 | `refuse` |
| **合计** | **60** | — |

- 每条金标至少记录 `question`、测试用户、`required_doc_ids`、`forbidden_doc_ids` 和 `expected_behavior`。冲突题的两个应引文档都列入 `required_doc_ids`；拒答题不得出现禁止文档的 ID、标题或正文。
- 未授权用户对跨部门、限定组、owner-only 和非成员项目文档的检索与回答中，正文及引用泄漏次数为 0。
- 授权用户能够检索其部门、项目或个人可见文档。
- 有效的新正式版本胜过过期旧版；草稿或非正式转述不得覆盖有效正式制度。
- 明确适用的部门细则按规则覆盖公司通用政策；同级有效冲突必须显式报告并引用两方。
- 无答案场景单独验证拒答，不把无相关证据的合成问题强行改成可回答问题。

#### 拒答与文档存在性探测

普通用户可见响应只允许 `answer` 和 `refuse` 两种状态。`state_conflict` 是评测金标行为，不是额外的公开状态；公开响应使用 `answer`，在正文中明确说明冲突并引用两方。所有拒答（无权限、查不到、无证据）共用固定模板：

```json
{
  "request_id": "req_example",
  "status": "refuse",
  "answer": "抱歉，我无法根据可访问的资料回答这个问题。",
  "citations": [],
  "evidence": []
}
```

公开响应 schema 不包含 `deny_reason`、`blocked_doc_ids`、受限文档标题/ID、候选片段或 `retrieval_debug`。对照测试去除 `request_id` 和 `timestamp` 后，对比 JSON 响应必须完全相同；有权限文档与真实不存在文档使用同样的拒答结构和 HTTP 200 状态。拒答不能先输出部分答案或引用；SSE 场景以一个完整 refusal event 输出。

探测矩阵必须包含：

1. 普通用户直问存在但无权文档的标题。
2. 以相同句式询问不存在的文档，并与第 1 条作响应等同性断言。
3. 对无权文档使用标题、改写、正文片段三种问法。
4. 拒答后追问文档是否存在。
5. 检查响应体中受限标题和正文片段出现次数为 0。
6. 授权用户询问同一文档作为存在性正对照，确认文档确实已入索引。
7. 普通用户访问 trace/eval 输出时，不得获得 `deny_reason`、文档 ID 或标题。
8. 管理员审计通道可记录真实拒因；普通用户 token 访问审计通道必须返回 403。

同一套 ACL 决策必须覆盖 Milvus 预过滤、本地回退索引、引用/证据构建和评测输出；复用并扩展 `resolve_access_policy` 与 `chunk_should_be_visible`，不新建平行 ACL 实现。拒绝与不存在的请求走同一条 ACL-filtered 检索路径，不使用可区分的提前返回分支。逐次请求的毫秒延迟受调度和网络影响，不能要求数值完全相等；需验证无确定性 fast-fail 分支，并在受控重复测试中比较延迟分布。任何启用的回答缓存都必须把有效 ACL principal 集合纳入缓存键。

普通用户响应与内部审计分离。拒答的真实原因及特权对照结果只写入受保护的审计通道；受限候选、检索 trace、评测输出和本地回退内容均不得从普通 API/SSE 响应泄漏。当前 `KnowledgeAnswerPayload` 会返回包含候选信息的 `retrieval_debug`，需改为仅由管理员授权访问的诊断通道，普通用户响应不含该字段。

## 参考资料

- [EnterpriseRAG-Bench GitHub 仓库与 Quickstart](https://github.com/onyx-dot-app/EnterpriseRAG-Bench)
- [EnterpriseRAG-Bench 数据集卡](https://huggingface.co/datasets/onyx-dot-app/EnterpriseRAG-Bench)
- [EnterpriseRAG-Bench 数据生成方法](https://github.com/onyx-dot-app/EnterpriseRAG-Bench/blob/main/methodology.md)
- [项目开源准备计划：语料、评测集和验收指标](../plans/2026-12-12-enterprise-agent-open-source-readiness.md)
