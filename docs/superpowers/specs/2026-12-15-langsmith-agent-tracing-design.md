# Tongtong LangSmith Agent 追踪接入设计

## 目标

在 Tongtong 本地开发环境启用 LangSmith 对 LangGraph 对话执行的追踪，并将 trace 路由到已注册的 `tongtong` Agent 的 `local` 环境。使用官方维护的 `langchain-agent-tracing` skill 指导接入和验证。

## 当前事实

- 项目使用 LangGraph `StateGraph` 编排办公助手，`ChatService` 通过图的 `ainvoke` 执行对话。
- 项目依赖中已包含 `langsmith`；配置模块已有追踪开关、API Key、项目名和 Endpoint，并在启动时同步给 LangChain/LangSmith SDK。
- 当前配置未支持 `LANGSMITH_AGENT_ID` 和 `LANGSMITH_AGENT_ENVIRONMENT`；现有默认项目名会被导出为项目路由变量。
- 图调用已有 conversation `session_id`，并将它作为 LangGraph checkpoint 的 `thread_id`，但尚未将其放入 trace metadata。
- 本机 `backend/.env` 已存在且被 Git 忽略；检查只确认 LangSmith API Key 当前为空或占位值，未读取或打印密钥内容。
- 工作区已有用户修改 `docs/handoffs/EXP-02-team.md`，本工作不得覆盖或提交该文件。

## 方案与取舍

采用 LangGraph/LangChain 的原生自动追踪。只配置 SDK 环境变量，不再对图额外套 `traceable`，避免重复 span 或断开的 run tree。保留项目路由作为未配置 Agent 路由时的兼容模式；启用 Agent 路由时，清除项目路由环境变量。

不采用手动 wrapper 或 OpenTelemetry：本项目已使用 LangGraph 自动追踪，手动 wrapper 有重复记录风险；当前也没有 OpenTelemetry 管线。

## 配置与路由

- 设置 `LANGSMITH_ENDPOINT=https://api.smith.langchain.com`。
- 设置 `LANGSMITH_AGENT_ID=tongtong` 和 `LANGSMITH_AGENT_ENVIRONMENT=local`。
- API Key 继续由开发者自行保存于被忽略的 `backend/.env`，不提交、不输出、不写入文档。
- 只有本地 `.env` 配置好真实 API Key 后，才启用 `LANGSMITH_TRACING_V2=true`；仓库模板默认保持关闭。
- 当 Agent ID 和环境均配置时，运行时设置 Agent 路由，并移除 `LANGSMITH_PROJECT`、`LANGCHAIN_PROJECT`、`LANGCHAIN_SESSION`，防止旧项目配置覆盖或分流 trace。没有 Agent 路由时，原有项目路由行为保持兼容。
- `.env.example` 提供 Endpoint、Agent ID 和 Environment 的非秘密示例值；API Key 仍是占位符。

## Trace 结构与隐私

- LangGraph 原生自动追踪负责根 run、图节点和模型调用，不重复手工埋点。
- 在图调用配置的 metadata 中写入现有会话 `session_id` 对应的 `thread_id`，便于按多轮会话筛选；不将 user ID、部门或客户端 IP 加入 metadata。
- 本地开发允许 LangSmith 收集完整 trace 输入和输出，仅用于合成或脱敏数据验证。真实员工信息、薪酬、身份证号和私有文档不得用于本地试跑；生产脱敏仍是独立后续工作。
- tracing 默认关闭；关闭时明确设置 SDK tracing 开关为 false。

## 验证

1. 单测验证配置映射、Agent 路由清理旧项目路由、未配置 Agent 时项目路由兼容、关闭 tracing 行为，以及图调用包含 thread metadata。
2. 运行相关后端单测与现有聊天/图测试。
3. 配置真实 API Key 后启动后端，以合成问题跑一轮聊天。
4. 在 LangSmith `tongtong` Agent 的 `local` 环境确认 trace 路由正确、节点和模型调用只出现一次、`thread_id` 可见，并检查输入/输出没有测试之外的真实隐私数据。
5. 若未配置真实 API Key，测试只能验证本地配置和代码行为，不宣称远端 trace 已验证。

## 安装技能

原始 `langchain-ai/langsmith-skills` 仓库已弃用。使用官方迁移后的 `langchain-ai/langchain-skills` 仓库中的 `langchain-agent-tracing` skill，并将其安装到当前用户的 Agent skill 目录；不把技能副本或 Agent 全局配置提交进项目仓库。
