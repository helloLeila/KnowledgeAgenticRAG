# LangSmith Agent 追踪接入实施计划

> **执行说明：** 按任务逐项推进；可使用 `superpowers:subagent-driven-development`（推荐）或 `superpowers:executing-plans` 技能。每项步骤使用复选框跟踪。

**目标：** 将 Tongtong 的本地 LangGraph 对话 trace 自动发送至 LangSmith 已注册 Agent `tongtong` 的 `local` 环境，并能按对话线程检查 trace。

**架构：** 使用 LangGraph/LangChain 现有原生自动追踪，不对图额外套 `traceable`。后端配置支持 Agent 路由；Agent 路由启用时清理旧 Project/Session 路由变量；图调用 metadata 使用现有 conversation session ID 作为 `thread_id`。本地追踪默认关闭，只有用户配置真实 LangSmith API Key 并明确开启后才会上传 trace。

**技术栈：** Python 3、Pydantic Settings、FastAPI、LangGraph、LangSmith、pytest、官方 `langchain-agent-tracing` skill。

---

## 文件职责

- `backend/app/core/config.py`：新增 Agent ID 和环境配置；将配置导出到 SDK；Agent 路由激活时清理 Project/Session 旧路由。
- `backend/tests/test_settings.py`：验证配置映射、路由互斥、旧 Project 模式兼容和 tracing 关闭。
- `backend/app/services/chat_service.py`：把 conversation ID 显式放入 LangGraph invocation 的 trace metadata。
- `backend/tests/test_chat_service.py`：验证聊天图调用的 checkpoint thread ID 与 trace metadata thread ID 一致。
- `backend/.env.example`：列出 endpoint、agent id、environment 和 API Key 配置；仓库模板保持 tracing 默认关闭且不含真实 Key。
- `docs/后端启动手册.md`：新增 LangSmith 安全配置、启动、验证、排错、关闭步骤。
- `docs/superpowers/specs/2026-12-15-langsmith-agent-tracing-design.md`：已批准的设计依据；实施时不改写设计范围。
- 用户本机 `backend/.env`：作为忽略文件只在本机配置，不提交、不打印。保留文件中其他已有配置和秘密。
- 用户级 Agent skills 目录：安装官方迁移后的 `langchain-agent-tracing`，不将技能副本放入仓库。

## Task 1：安装并阅读官方追踪技能

**文件：**
- 不修改项目文件。
- 用户级 Agent skills 目录安装 `langchain-agent-tracing`。

- [ ] **步骤 1：安装官方迁移版本技能**

在项目根目录执行：

```bash
npx skills add langchain-ai/langchain-skills --skill langchain-agent-tracing --global --yes
```

预期：安装器报告安装成功，安装目录在用户级 Agent skills 范围内。不要运行弃用仓库 `langchain-ai/langsmith-skills` 的安装器。

- [ ] **步骤 2：确认安装的技能名称与来源**

检查用户级技能目录中 `langchain-agent-tracing/SKILL.md`，确认 `name` 为 `langchain-agent-tracing`，内容来自 `langchain-ai/langchain-skills`。不要输出或修改其他用户技能。

- [ ] **步骤 3：按技能读取 LangSmith agent destination 和 tracing 指引**

重点确认 Agent ID 是已注册的稳定 ID、Agent 环境名大小写规范、旧 Project 路由兼容风险、LangGraph 自动追踪方式，以及 SDK 元数据配置方式。若官方技能/API 说明与本文实现片段有差异，采用当前 SDK 官方方式并更新后续任务及测试。

## Task 2：先测试并实现配置路由

**文件：**
- 修改：`backend/tests/test_settings.py`
- 修改：`backend/app/core/config.py`

- [ ] **步骤 1：为 Agent destination 写失败测试**

在 `backend/tests/test_settings.py` 增加测试：构造 `Settings(_env_file=None, langsmith_tracing_v2=True, langsmith_api_key="test-key", langsmith_project="legacy-project", langsmith_endpoint="https://api.smith.langchain.com", langsmith_agent_id="tongtong", langsmith_agent_environment="local")` 并调用 `apply_runtime_env()`。断言：
  - `LANGSMITH_AGENT_ID == "tongtong"`
  - `LANGSMITH_AGENT_ENVIRONMENT == "local"`
  - `LANGSMITH_ENDPOINT == "https://api.smith.langchain.com"`
  - `LANGSMITH_TRACING == "true"`
  - `LANGSMITH_PROJECT`、`LANGCHAIN_PROJECT`、`LANGCHAIN_SESSION` 不存在于环境变量
  - `LANGSMITH_API_KEY` 仍设置为测试用假值

用 `monkeypatch` 清除/回滚这些环境变量，避免测试间共享污染。

- [ ] **步骤 2：运行新测试确认失败**

运行：

```bash
cd backend && TONGTONG_TESTING=1 ../../../.venv/bin/python -m pytest tests/test_settings.py -q
```

预期：Agent 字段尚不存在导致测试失败；确认失败来自待实现配置，而不是导入或测试环境问题。

- [ ] **步骤 3：为旧 Project 模式写兼容测试**

新建测试 Settings 时不设置 Agent ID 与环境，并预置旧 Agent destination 变量为旧值。调用 `apply_runtime_env()` 后断言 Agent destination 变量已清除，`LANGSMITH_PROJECT` 与 `LANGCHAIN_PROJECT` 仍映射为当前 `langsmith_project`。不要求兼容模式清理 `LANGCHAIN_SESSION`；仅在 Agent destination 模式下清理它。

- [ ] **步骤 4：为不完整 Agent destination 写失败测试**

构造只提供 `langsmith_agent_id="tongtong"` 而没有 `langsmith_agent_environment` 的 Settings，断言调用 `apply_runtime_env()` 抛出 `ValueError`，错误消息指出 Agent ID 和 environment 必须同时设置。另一个对称用例只提供 environment，断言同样明确失败。

- [ ] **步骤 5：运行配置测试确认新行为先失败**

运行同一 `pytest tests/test_settings.py -q` 命令。预期：新 Agent 路由测试失败，旧 Project 路由测试通过。

- [ ] **步骤 6：实现 Agent 路由配置**

在 `Settings` 中新增：

```python
langsmith_agent_id: str = ""
langsmith_agent_environment: str = ""
```

在 `apply_runtime_env()` 中：

1. Agent ID 和 environment 都非空时，设置 `LANGSMITH_AGENT_ID`、`LANGSMITH_AGENT_ENVIRONMENT`，删除 `LANGSMITH_PROJECT`、`LANGCHAIN_PROJECT`、`LANGCHAIN_SESSION`。
2. Agent ID 和 environment 均未配置时，删除进程中继承来的 Agent destination 变量；如有 `langsmith_project`，继续设置当前/兼容项目名变量。
3. 只提供 Agent ID 或只提供 environment 时显式报配置错误，不静默退回 Project destination；用 `ValueError` 说明两个设置必须同时提供。
4. tracing 开关仍显式写 `LANGSMITH_TRACING` 和 `LANGCHAIN_TRACING_V2`，默认 false；API Key 只在非空时设置，绝不记录日志。
5. Endpoint 设置 `LANGSMITH_ENDPOINT` 和兼容的 `LANGCHAIN_ENDPOINT`。

- [ ] **步骤 7：运行配置测试**

运行：

```bash
cd backend && TONGTONG_TESTING=1 ../../../.venv/bin/python -m pytest tests/test_settings.py -q
```

预期：所有配置测试通过，包括原有 tracing true/false 行为和新 destination 行为。

## Task 3：将 conversation thread metadata 传给 LangGraph

**文件：**
- 修改：`backend/app/services/chat_service.py`
- 新建：`backend/tests/test_chat_service.py`

- [ ] **步骤 1：写聊天服务 invocation metadata 测试**

创建一个隔离的 `ChatService`，用 async mock 替换图的 `ainvoke`、history service、contextual followup；使用 `AsyncMock` 返回包含 `final_answer` 的状态，并创建测试 `SSEStreamer`。调用 `run_streaming_chat()` 后断言：
  - graph `configurable.thread_id` 仍等于传入 `session_id`
  - graph config 的 `metadata.thread_id` 等于同一个 `session_id`
  - metadata 不包含 `user_id`、`department`、`client_ip`
  - 输入 state 与 SSE 完成处理保持既有行为

metadata 的命名和值必须与官方 skill 和 LangSmith 当前 thread grouping 文档核对；若当前 SDK 需要另一种标准 key，使用官方要求 key，并让断言同步一致。

- [ ] **步骤 2：运行新测试确认失败**

运行：

```bash
cd backend && TONGTONG_TESTING=1 ../../../.venv/bin/python -m pytest tests/test_chat_service.py -q
```

预期：失败仅因为 invocation config 尚无 trace metadata。

- [ ] **步骤 3：最小修改 graph invocation config**

把当前第二个位置参数从：

```python
{"configurable": {"thread_id": session_id}}
```

改为等价并包含 metadata 的 LangGraph config：

```python
{
    "configurable": {"thread_id": session_id},
    "metadata": {"thread_id": session_id},
}
```

保留现有 `context=GraphRuntimeContext(...)` 以及图状态输入，不将身份字段、IP、查询内容或检索文档复制到 metadata。

- [ ] **步骤 4：运行聊天服务测试**

运行：

```bash
cd backend && TONGTONG_TESTING=1 ../../../.venv/bin/python -m pytest tests/test_chat_service.py -q
```

预期：测试通过，且 SSE、history 和 LangGraph checkpoint 行为不变。

## Task 4：补环境模板和中文使用说明

**文件：**
- 修改：`backend/.env.example`
- 修改：`docs/后端启动手册.md`

- [ ] **步骤 1：更新安全的环境变量模板**

保留模板里的 `LANGSMITH_TRACING_V2=false`。保留 API Key 占位符，不填写用户凭据。Endpoint 固定为用户要求的值，并增加非秘密 Agent routing 默认：

```dotenv
LANGSMITH_TRACING_V2=false
LANGSMITH_API_KEY=<YOUR_LANGSMITH_API_KEY>
LANGSMITH_ENDPOINT=https://api.smith.langchain.com
LANGSMITH_AGENT_ID=tongtong
LANGSMITH_AGENT_ENVIRONMENT=local
```

移除模板中的 `LANGSMITH_PROJECT`，避免它与 Agent destination 同时配置。注释说明 API Key 只能放入被忽略的 `backend/.env`，示例模板默认关闭追踪。

- [ ] **步骤 2：在后端启动手册新增操作章节**

说明：
  - `backend/.env.example` 复制为 `backend/.env` 只在文件不存在时执行，不能覆盖已有本地配置。
  - 用户自行登录 LangSmith、确认已注册 `tongtong` agent、获取目标 workspace 的 API key；Key 不通过聊天提供、不进 Git。
  - 本机 `.env` 中启用 `LANGSMITH_TRACING_V2=true`，填写自己的 Key，并使用 Endpoint/Agent ID/environment 三个指定值。
  - 修改 `.env` 后重启后端；项目加载设置时会同步 SDK 环境变量。
  - 仅用合成/脱敏问题验证；Trace 会发送输入、输出以及 LangGraph/model 子调用数据。
  - 在 Agent 的 `local` environment 中检查 destination、thread grouping、trace run tree 和是否重复。
  - 排查 workspace/key/endpoint/agent ID/environment、环境变量中的陈旧 `LANGCHAIN_PROJECT`，并检查重启和 tracing 开关。
  - 关闭方式是把本地开关设为 false 并重启。
  - 清楚区分“单测通过”与“使用真实凭据完成远端 trace 验证”。

- [ ] **步骤 3：检查模板没有真实密钥**

运行：

```bash
git diff -- backend/.env.example docs/后端启动手册.md
```

人工确认 diff 只含占位 API Key 与用户指定的公开 Agent destination 值，不含任何真实凭据。

## Task 5：更新本地私有配置并做远端验收

**文件：**
- 本地忽略文件：`backend/.env`，不提交。
- 不得修改：`docs/handoffs/EXP-02-team.md` 现存用户改动。

- [ ] **步骤 1：安全更新本机 `.env` 的非秘密键**

仅用本地编辑器修改 `backend/.env` 中以下配置，不读取/输出其他 Key 值：

```dotenv
LANGSMITH_TRACING_V2=false
LANGSMITH_ENDPOINT=https://api.smith.langchain.com
LANGSMITH_AGENT_ID=tongtong
LANGSMITH_AGENT_ENVIRONMENT=local
```

保留用户自己的 `LANGSMITH_API_KEY` 值；如果为空/占位，要求用户在编辑器本地添加，不从聊天输入，也不尝试打印。保持 tracing 关闭直到 API Key 确认有效。

- [ ] **步骤 2：确认本机 `.env` 不会进入 Git**

运行：

```bash
git check-ignore -v backend/.env
git status --short -- backend/.env
```

预期：第一条显示被忽略规则，第二条无输出。

- [ ] **步骤 3：本地配置存在真实 Key 后才开启**

用户在本机编辑器确认已填入属于目标 workspace 的真实 LangSmith API Key 后，才将 `LANGSMITH_TRACING_V2=true`，重启后端；不要通过 shell `echo`、`cat`、调试日志或对话显示该值。

- [ ] **步骤 4：运行目标单测集**

运行：

```bash
cd backend && TONGTONG_TESTING=1 ../../../.venv/bin/python -m pytest tests/test_settings.py tests/test_chat_service.py tests/test_chat_stream_api.py -q
```

预期：目标测试全部通过；`test_chat_stream_api.py` 覆盖现有 SSE 聊天 API 集成行为。

测试聊天 API 可能会写入 `backend/data/chat_history.json`。所有命令只在隔离 worktree 运行；测试前确认其状态干净，测试后核对 diff，并只在确认变化由该测试生成后恢复该单一文件。

- [ ] **步骤 5：执行端到端安全验证**

用户自行启动本地后端及前端，发送合成内容（例如“请介绍虚构办公助手 Atlas，不包含真实企业数据”）。确认 UI 正常收到 SSE 响应。随后在 LangSmith `tongtong` Agent 的 `local` environment 核验：
  - trace 出现在指定 Agent/environment 和 endpoint 对应 workspace；
  - LangGraph 图和模型子调用形成一个 trace tree，无手工 wrapper 导致的重复根记录；
  - 每个对话 root 和子调用可按同一 `thread_id` 过滤；
  - 不含真实员工信息、内部文档、API Key 或其他私密内容。

没配置真实 Key 或无法访问控制台时，只报告单测/配置检查结果，不声称远端 trace 验证完成。

## Task 6：检查、提交与同步

**文件：**
- 提交仅包含本任务新增或修改的代码、测试、示例配置、启动文档及本计划/设计文档。
- 排除用户已有改动 `docs/handoffs/EXP-02-team.md` 和本地 `backend/.env`。

- [ ] **步骤 1：检查最终变更与格式**

运行：

```bash
git diff --check
git status --short
```

确认没有 `.env`、真实 API Key、用户现存的 `EXP-02-team.md` 改动或无关文件进入提交。

- [ ] **步骤 2：运行最终聚焦测试**

运行：

```bash
cd backend && TONGTONG_TESTING=1 ../../../.venv/bin/python -m pytest tests/test_settings.py tests/test_chat_service.py tests/test_chat_stream_api.py -q
```

预期：全部通过；根据真实输出报告通过数量。

- [ ] **步骤 3：提交 LangSmith 接入**

```bash
git add backend/app/core/config.py backend/tests/test_settings.py backend/app/services/chat_service.py backend/tests/test_chat_service.py backend/.env.example docs/后端启动手册.md
git diff --cached --check
git commit -m "feat: route LangSmith traces to tongtong local agent" -m "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
```

不要 amend 已有设计提交；不要提交 `backend/.env` 或已有用户文档编辑。

## 设计覆盖复核

- Agent `tongtong` 和环境 `local`、指定 Endpoint：Task 2 与 Task 4。
- 官方迁移版 tracing skill 安装及使用：Task 1。
- 原生 LangGraph tracing、不产生重复包装、trace thread metadata：Task 3 与 Task 5。
- Trace 输入输出隐私边界：Task 4 与 Task 5。
- 本地 Key 保护与默认关闭：Task 4 与 Task 5。
- 旧 Project destination 兼容和 Agent destination 路由互斥：Task 2。
- 测试、文档、提交边界和远端验收：Task 2–6。
