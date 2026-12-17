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
- 不在知识 chunk 尚未入库前生成正式中文问答评测集。按 chunk 生成最多 8 类候选样本的工厂属于后续阶段。
- 不将模拟材料描述成真实企业内部文件，也不使用真实员工个人信息。
- 不迁移业务数据或知识元数据到新的关系型数据库。本阶段沿用项目现有文件原件、JSON 文档元数据和 Milvus 检索索引架构。

## 公开基准事实与适用范围

EnterpriseRAG-Bench 模拟单一公司 Redwood Inference，官方 Hugging Face 数据卡标注语言为英文，提供 500,000+ 文档和 500 道带参考答案与相关文档 ID 的问题。文档 Parquet 文件约 1.41 GB；数据集和 GitHub 代码仓库均标注 MIT。

官方问题类别已包含 20 道 `Conflicting Info` 和 20 道 `Info Not Found`；另提供 100 道 metadata-dependent 问题。因此，项目不能声称“公开基准没有冲突问题”。本项目的差异化重点是带用户、部门和可见范围约束的 ACL，以及将 ACL、文档有效期、正式性和适用范围组合起来处理版本冲突。

5,000 文档 slice 仅用于 smoke test。只对其包含全部 gold document IDs 的问题子集做本地验证；报告中注明文档和问题子集。此结果不是官方全量 leaderboard 分数。生成的中文版是独立数据集，也不得与官方英文 leaderboard 横向排名。

官方 generator 要求配置 OpenAI 或 Anthropic LLM；官方 Quickstart 指出项目文档和高量文档步骤是主要 LLM 成本。中文版生成不是零成本任务。先生成小批试样，记录模型、提示词版本、输入输出 token/费用估计并由用户确认，再扩大到完整规模。

## 中文企业语料设定

### 企业背景

使用一个统一的虚构中国 AI SaaS 企业设定，具体公司名称由初始化脚手架确定。语料使用简体中文，涵盖 HR、财务、IT/安全、差旅及其关联项目。所有部门、员工、项目、制度、金额、日期和编号均为虚构。

### 生成阶段

1. 设计并审阅公司简介、组织部门和角色、产品与项目、知识源类型及目录结构。
2. 生成相互引用的核心正式制度、流程和项目文档，建立稳定事实基线。
3. 先生成小批试样并检查语言、跨文档一致性、元数据和 API 成本。
4. 用户确认后，按批生成其余文档至 1,000 篇目标。高量生成可使用 EnterpriseRAG-Bench 的主题脚手架思路；关键制度与跨文档关系由核心文档和程序校验约束。
5. 生成后执行重复、缺字段、无效引用、部门归属、编号/金额/日期一致性和文档数量检查。未通过校验的文档不得标为可检索的 active 文档。

文档类型覆盖正式政策、经批准的流程/操作手册、项目资料、FAQ/支持记录及非正式沟通材料。具体数量比例由审阅过的公司和知识源脚手架确定，并写入 manifest；不复制 benchmark 的英文 source 数量分布。

## 数据存储与导入

### 原始数据

- 中文生成后的原始文档和 manifest 放入独立、版本化目录 `backend/data/seed_docs/enterprise_cn/`。
- 每篇文档使用稳定 `doc_id`。manifest 至少记录：`doc_id`、文件路径、标题、`department`、`visibility_scope`、`owner_user_id`、`project_ids`、`doc_type`、`source_type`、`status`、`version`、`is_latest`、`effective_at`、`expires_at`、`authority_level`、`applicability_scope` 和内容 checksum。
- 固定的原始文档和 manifest 是可复现的知识源；不把 Milvus 索引或本地回退索引提交到 Git。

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
3. **权威性与适用范围**：正式且适用于当前查询范围的政策优先于草稿、邮件/聊天转述等非正式材料。部门细则只有明确声明适用于该部门并覆盖公司通用规则时，才优先于公司级制度。
4. **同级冲突**：同一范围、同一权威级别且均有效的正式材料仍相互矛盾时，系统不得任意挑选一方；回答应指出冲突并引用双方，或拒绝给出单一结论。

为了使上述规则可校验，需在文档和 chunk 元数据中保留 `authority_level` 与 `applicability_scope`；这两个字段与 `visibility_scope` 分开，分别表示材料权威性、规则适用范围和用户访问权限。测试身份覆盖全公司、HR、Finance、IT/Security、项目成员和文档所有者。

## 验收

### 基准 smoke test

- 从官方 5,000 文档 slice 导入文档；记录来源、许可证、slice 标识和文件 checksum。
- 只运行 gold document IDs 全部在该 slice 中的问题子集。
- 验证文档解析、元数据映射、chunking、索引查询和答案/检索结果导出格式。
- 输出明确标注为 smoke test，不宣称完整 benchmark 或 leaderboard 成绩。

### 中文语料与接入

- 版本化语料包含 1,000 篇唯一文档；按统一 512/128 切分后，以 Milvus 中实际可检索的 active chunk 数报告，目标约 10,000。
- 所有 active 文档具有有效稳定 ID、checksum、部门、可见范围、版本和有效期元数据。
- 重跑导入不增加重复文档；输入文档数、索引成功数和 chunk 数能够追溯。
- 对每个被使用的元数据过滤条件运行单元/集成测试；索引失败或解析失败文档不会作为 active 结果返回。

### 权限与冲突

- 未授权用户对跨部门、私有和非成员项目文档的检索与回答中，正文及引用泄漏次数为 0。
- 授权用户能够检索其部门、项目或个人可见文档。
- 有效的新正式版本胜过过期旧版；草稿或非正式转述不得覆盖有效正式制度。
- 明确适用的部门细则按规则覆盖公司通用政策；同级有效冲突必须显式报告并引用两方。
- 无答案场景单独验证拒答，不把无相关证据的合成问题强行改成可回答问题。

## 参考资料

- [EnterpriseRAG-Bench GitHub 仓库与 Quickstart](https://github.com/onyx-dot-app/EnterpriseRAG-Bench)
- [EnterpriseRAG-Bench 数据集卡](https://huggingface.co/datasets/onyx-dot-app/EnterpriseRAG-Bench)
- [EnterpriseRAG-Bench 数据生成方法](https://github.com/onyx-dot-app/EnterpriseRAG-Bench/blob/main/methodology.md)
- [项目开源准备计划：语料、评测集和验收指标](../plans/2026-12-12-enterprise-agent-open-source-readiness.md)
