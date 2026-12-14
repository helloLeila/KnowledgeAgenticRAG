# EXP-02《五会话并行编排实验手册》

更新日期：2026-12-14。

## 一. 目标与验收边界

本实验验证用户给出的团队协作模式的轻量版：**总控 Agent 确认固定契约、生成任务书 → 五个独立 Worker 会话并行 → 四个独占 Worktree 交付 → 串行总装 → 独立审查、QA 双签。**

EXP-01 只验证两个串行会话通过文件交接。验证批量会话、并发和工作树，请使用本文的 EXP-02 入口。

| 必须看到的证据 | 成功标准 |
|---|---|
| 总控确实是一个 Agent 会话 | COORD 有实际捕获的 thread ID，输出结构化任务书 |
| 五路真实并行 | W1–W4、AUDIT 共五个不同 thread ID，实际采样到五会话同时活跃 |
| 四路写入隔离 | 四个独立 Git Worktree，各自只新增两个白名单文件 |
| 共享入口串行处理 | 五路全部完成并验收后，执行器逐条 cherry-pick；随后仅 INT 写共享入口 |
| 写、审、测分离 | REVIEW 与 QA 为两个新建只读会话；任一拒绝则整体失败 |
| 完整批次身份可追溯 | 9 个不同会话 ID、各自 PID/PPID、任务来源、提交哈希、契约 SHA-256 |
| 结果可复验 | 冻结测试不允许 Worker 修改，QA 实跑后执行器独立再跑一次 |

实验代码和 Git 操作都位于 `demo-dispatch/team-runs/<本次运行>/` 下的独立小仓库。实验不向业务仓库提交代码，不执行 main 落地、Docker 部署或真实认证改造。

这里实现的是“Agent 任务书 + 受控执行器”结构：**Agent 负责任务内容；Python 负责固定门禁图、创建进程、并发、超时和 Git 总装。** 日志中的 `coordinator_thread_id` 是任务指挥关系，`os_parent_pid` 是操作系统真实父进程，二者分别记录。

固定契约、阶段依赖图、精确回执字段和输出模板直接内嵌到 COORD 的输入。总控在模板内补充简短任务说明，不能重新设计阶段顺序。输出 schema 限定角色及相对路径，执行器另外核对契约原文，避免出现额外签名、绝对路径或把并行任务改成串行的草案。

## 二. 会话与阶段

### （一）为什么并行五路，最终有九个会话

| 阶段 | 会话 | 数量 | 权限与作用 |
|---|---|---:|---|
| 冻结契约 | COORD | 1 | 只读，生成五角色任务书、冻结契约、集成及验收说明 |
| 并行执行 | W1、W2、W3、W4 | 4 | 每人一个写入 Worktree，文件独占 |
| 同批只读审查 | AUDIT | 1 | 与四个写入 Worker 并行，审查已经冻结的任务契约；通过后才允许总装 |
| 串行总装 | INT | 1 | 独立集成 Worktree，只新增共享入口 |
| 最终双签 | REVIEW、QA | 2 | 两个独立只读会话，审查源码与执行冻结测试 |
| 合计 | 全部新会话 | **9** | 并行执行批次目标 **5**；不要求九个同时运行 |

与生产模式相比，这里由 COORD 完成初始契约冻结，AUDIT 在五路批次中并行检查契约，并在总装前设置放行门禁。没有把五角色 PRD/设计讨论、失败重派、跨模型分层和多轮修复全部塞进一次实验。

```text
COORD（只读，输出任务书及契约）
  │
  └─ 固定门禁校验通过
       │
       ├─ W1：subtotal.py ─┐
       ├─ W2：discount.py ─┤ 四个并行写入 Worktree
       ├─ W3：shipping.py ─┤
       ├─ W4：tax.py ──────┤
       └─ AUDIT：只读审查 ┤ 第五个并行会话
                          │
                 全部完成 + 交付验收通过
                          │
                 串行 cherry-pick 四份提交
                          │
                 INT：写共享入口 checkout.py
                          │
                 REVIEW + QA：独立只读双签
                          │
                 执行器复验测试 → passed
```

### （二）小任务具体是什么

实现整数“分”为单位的订单报价，避免浮点金额误差：

| Worker | 独占源码 | 冻结规则 | 接线清单 |
|---|---|---|---|
| W1 | `parts/subtotal.py` | `subtotal(prices) = sum(prices)` | `wiring/W1.json` |
| W2 | `parts/discount.py` | `discount(subtotal) = subtotal // 10` | `wiring/W2.json` |
| W3 | `parts/shipping.py` | 折后金额 ≥10000 时运费 0，否则 500 | `wiring/W3.json` |
| W4 | `parts/tax.py` | `tax(discounted) = discounted // 20` | `wiring/W4.json` |

INT 导入四个模块实现 `checkout(prices)`，返回 subtotal、discount、shipping、tax、total。冻结测试覆盖 `[6000, 6000]`、`[1000, 2000]`、`[9999]`、`[1, 2, 3]` 和空列表。每份接线清单必须带本次契约的 SHA-256，错路径、漏文件或错版本都阻断。

本实验聚焦正常输入与编排证据，未扩展到真实订单的参数校验、退款和税务规则。

### （三）测试命令按阶段分配

W1–W4 的 `Context.test_command` 是参数数组，使用 `python -B -c` 直接导入各自模块，覆盖零值、整数取整和运费阈值。Worker 按该数组执行，不需要创建测试文件。四路交付后，执行器独立运行相同测试，结果写入 `<任务>.verification.json`；通过后才提交并进入串行总装。

`verify_checkout.py` 依赖 INT 才创建的 `checkout.py`。Writer 阶段禁止运行该集成测试、`unittest discover` 或全量 `pytest`，也禁止创建占位入口。集成测试在 INT 接线完成后执行，由 QA 实跑并由执行器复验。

## 三. 两终端运行

### （一）先做一次单会话探针

在普通 macOS Terminal 或 iTerm 中执行：

```bash
cd <仓库根目录>
.venv/bin/python bin/dispatch_team.py --probe-only
```

预期末行是 `RESULT=probe_passed`。探针只启动 COORD，确认当前终端的认证、网络、结构化输出和冻结契约可用，不会派发五路 Worker。探针失败时先区分：

- **没有会话 ID、进程退出非零**：查看本次 `COORD.stderr.log`，定位初始化或配置错误。
- **已有会话 ID、很快退出非零**：优先看观测器显示的上游错误。`error`、`turn.failed` 可能只存在于 `COORD.jsonl`；stderr 只有 MCP 告警时也不能据此判断失败原因。
- **已有会话 ID，但等待超时**：查看进度及 `COORD.jsonl`。工具命令、中间消息、最终消息和 `turn.completed` 是不同证据；必须收到回合完成事件并通过回执校验后才能派发。

失败后不启动五路任务。单纯延长超时不能验证总控是否遵守任务图。

### （二）终端 A：启动完整实验

```bash
cd <仓库根目录>
.venv/bin/python bin/dispatch_team.py
```

A 终端首先打印 `RUN_DIR=.../demo-dispatch/team-runs/<本次目录>`，随后显示关键阶段和任务进度。它不会自动打开第二个终端。

默认使用应用内 Codex CLI 和当前模型；本轻量实验显式请求 `medium` 推理强度，避免无意继承全局 `high` 配置。可用 `--codex /绝对路径` 指定 CLI，用 `--model 模型名` 选择模型，用 `--effort low|medium|high|xhigh|inherit` 选择请求的推理强度；`inherit` 沿用 CLI 配置。每个会话的超时默认 240 秒，可用 `--timeout` 调整。模型名和推理强度仅作为请求参数记录，本实验没有验证中转服务内部的实际模型身份或参数生效情况。

### （三）终端 B：看会话数量与并发过程

等 A 终端打印 RUN_DIR 后，在第二个窗口执行：

```bash
cd <仓库根目录>
.venv/bin/python bin/observe_team.py --latest
```

`--latest` 只选择最近一份 EXP-02 运行；EXP-01 的日志不会混入。绑定目录后不会自动跳到后续运行。多个实验同时启动时，用 A 的实际路径显式传入 `--run-dir`。

屏幕会逐项显示：

```text
[COORD] 启动 PID=... PPID=... 工作目录=...
[COORD] 新会话已建立 session=...；本次累计 1；并行批次 0/5；活跃 1
[COORD] 模型回合已启动
[COORD] 等待中：已用 15s/240s；最近活动 turn.started，距今 15s
[流程] 契约已冻结 SHA256=...
[W1] Worktree 就绪：...
[W1] 启动 PID=... PPID=...；任务总控 session=...
...
[W1] 新会话已建立 session=...
[W2] 新会话已建立 session=...
[W3] 新会话已建立 session=...
[W4] 新会话已建立 session=...
[AUDIT] 新会话已建立 session=...
[计数] 五路并行 | 新增会话 6/9 | 并行批次 5/5 | 活跃会话 5 | 进程 5 | 批次会话峰值 5/5
...
[W1] 串行合入 commit=...
[W2] 串行合入 commit=...
[W3] 串行合入 commit=...
[W4] 串行合入 commit=...
...
[REVIEW] 验收通过 证据=PASS
[QA] 验收通过 证据=PASS
[计数] 完成 | 新增会话 9/9 | 并行批次 5/5 | 活跃会话 0 | 进程 0 | 批次会话峰值 5/5
[结果] passed
```

这是输出格式示意，PID、会话 ID、时间和中间计数以实际运行记录为准。若没有采样到五会话同时活跃，流程会判失败并保留证据，不会把“启动了五个进程”冒充“五会话并行成立”。

A、B 两个终端都显示简洁活动记录，包括工具执行、消息阶段及每 15 秒一次的等待状态。中间消息只显示阶段与字符数，完整模型文本留在原始 JSONL。超时状态保存 `timeout_stage`、会话 ID、`last_activity` 和距上次活动的时间，区分未建会话、等待回合结束及等待进程退出。

收到 `error` 或 `turn.failed` 时，执行器提取嵌套 JSON 中的错误码、消息和参数，直接展示并中断后继任务。观测器也支持从旧版运行的原始 JSONL 恢复上游错误，无需重新运行模型即可诊断旧记录。

工具命令失败时，新运行的报错包含角色、命令、退出码、最后一行输出及原始日志位置。旧运行若只留下 `worker command did not exit successfully`，新版观测器同样会从该任务的 JSONL 恢复失败命令与异常；回放不会改变旧运行结果。

### （四）计数口径

- **新增会话**：本次日志中实际捕获的不同 `thread.started` ID，完整流程目标 9。
- **并行批次**：仅计算 W1–W4、AUDIT 的五个会话。
- **活跃会话**：已观察到会话建立、尚未观察到 `turn.completed`、对应进程仍存活的数量。
- **进程**：执行器本次启动且仍存活的 CLI 进程数量；启动进程不代表会话已经建立。
- **峰值**：轮询采样记录的最大值。它证明观察时段的会话重叠，不证明模型服务端 GPU 同时执行了五次推理。
- **回合完成**：模型输出已结束，CLI 可能还在清理；之后仍须验收进程退出和产物。

观测器启动得晚会回放历史语义事件，事件内保留当时计数。`Ctrl+C` 停止 B 终端只停止观测；A 终端 `Ctrl+C` 会中止执行，并尝试终止已派发进程组。受限系统若拒绝组信号，会退回回收直接子进程，并记录 `cancellation_scope=process`。

## 四. 门禁与失败处理

| 触发条件 | 处理 |
|---|---|
| 总控无法初始化、返回非法 JSON、篡改固定契约或扩大白名单 | 不启动 Worker |
| 任一 Worker 非零退出或超时 | 终止尚在运行的同批任务，跳过 INT/终审/QA |
| 两个任务出现相同 thread ID | 拒绝作为独立会话通过 |
| 未观察到五会话同时活跃 | 阻断总装，保留实际峰值 |
| 修改非独占文件、改 Git HEAD、漏产物或接线清单不匹配 | 阻断合入 |
| 串行 cherry-pick 冲突 | 立即停止，保留现场供检查 |
| INT 修改共享入口以外文件 | 阻断双签 |
| REVIEW 或 QA 拒绝、只读源码被改、QA 没有实跑测试证据 | 整体失败 |
| QA 表示通过，但执行器复验失败 | 整体失败 |

固定图中没有自动重试；每次重跑都会创建全新的实验目录和会话。这样可以先验证一次完整生命周期，避免重试掩盖失败。

白名单是执行后门禁，Worktree 是文件版本隔离；只读角色另外使用 CLI 的 `read-only` 策略。这些措施不等同于生产多租户安全边界。

## 五. 证据目录

| 文件或目录 | 作用 |
|---|---|
| `summary.json` | 当前阶段、任务依赖、状态、请求推理强度、PID/PPID、会话 ID、计数、峰值及最近活动 |
| `events.jsonl` | 带时间、序号和当时计数的语义事件，可完整回放 |
| `dispatch-plan.json` | 总控任务书、角色白名单、指挥会话 ID、执行器校验的固定依赖图 |
| `frozen-contract.md` | 冻结契约；SHA-256 写入状态和 Worker 接线清单 |
| `<任务>.context.json` / `.prompt.md` | 每个新会话收到的上下文和任务书 |
| `<任务>.jsonl` / `.stderr.log` | 原始事件与诊断输出 |
| `<任务>.last.json` | 最终回执；COORD/AUDIT/REVIEW/QA 为结构化 JSON |
| `W1.verification.json` 至 `W4.verification.json` | 执行器在各 Worker 工作树独立复验模块的退出码、stdout、stderr |
| `repo/` | 独立实验 Git 仓库和冻结测试基线 |
| `worktrees/W1` 至 `W4` | 四个并行写入 Worktree |
| `worktrees/INT` | 第五个 Worktree，用于串行总装 |
| `verification.json` | 执行器独立测试的退出码、stdout、stderr |

无需清理旧目录即可再次实验。这里使用的是独立玩具仓库；后续接入实际项目时，再替换项目来源与任务书，并保留门禁、事件格式和计数口径。

## 六. 验证记录与限制

当前实现配有真实进程、真实 Git Worktree 的自动化测试，模型输出由固定 CLI 替身提供。替身测试验证编排实现，不能作为真实模型会话成功的证据。

2026-12-14 验证结果：

- 实验测试共 24 项通过，包含 EXP-01 的 8 项和 EXP-02 的 16 项。覆盖总控内嵌输入、契约防篡改、只有中间消息时的超时诊断、含引号契约的 schema 兼容性、上游错误即时阻断和旧版日志的错误恢复；同时保留五会话重叠、独占路径、串行合入、双签阻断、失败取消、独立会话 ID 和单会话探针验证。新增三项覆盖：共享入口尚不存在时四路模块测试通过、提前执行集成测试仍被阻断且诊断明确、观测器从命令事件恢复工具失败根因。
- 项目完整验收 `make test-backend` 已再次执行，聊天记录通过 `CHAT_HISTORY_PATH` 隔离到临时目录。仍有既有失败：`backend/tests/test_web_search_node.py:169` 的 `test_weather_query_with_dali_city_name_does_not_require_ip`。该项未在本实验中修复，不能宣称项目全量测试通过。

真实模型探针已在当前工具环境尝试：

```text
运行：20261214-170045-dx091bfc
阶段：contract
COORD exit=1
新增真实会话：0
错误：failed to initialize in-process app-server client: Operation not permitted
后续八个任务：skipped
```

用户普通终端的第二次失败已读取原始证据：

```text
运行：20261214-171538-2avv3w1v
北京时间：2026-12-14 17:15:38 至 17:19:38
新增真实会话：1
COORD thread：01a273d6-11dd-7b83-91d8-5dfeb51e12f7
Context 与冻结测试读取：两次命令，均 exit=0
模型消息：多份 commentary 阶段 JSON 草案
完成事件：未收到 turn.completed
结果：240 秒超时，执行器终止进程组，exit=-9；后续八任务 skipped
```

这次已经越过初始化和本地文件读取，失败点是等待模型完成回合。草案中出现过绝对路径白名单、额外 wiring 签名和错误的串行阶段顺序；这些内容不符合执行器契约。仅凭现有记录，不能断定上游服务或传输层为何没有结束回合，也不能认为延长超时就会通过。

针对该记录，已固定总控输入与契约、收紧 schema、缩短任务书要求、显式请求 medium，并增加活动和超时诊断。17:28 在当前工具环境执行的真实探针 `20261214-172805-x3_28g4q`，仍在 app-server 初始化时报 `Operation not permitted`，新增会话为 0。

普通终端 17:30 的运行又提供了一项明确的兼容性错误：

```text
运行：20261214-173059-x2_tni93
北京时间：2026-12-14 17:30:59 至 17:31:03
新增真实会话：1；五路批次：0
上游错误码：invalid_json_schema
错误参数：text.format.schema
拒绝位置：properties.contract
错误原因：" is not allowed in string literals for structured outputs (strict=true)
```

该错误由上一版把含引号的完整契约放入 schema `enum` 引入，和前一次等待 240 秒的超时分开记录。现已移除契约全文的远端枚举约束，契约按普通字符串生成，仍由本地 `validate_plan` 逐字校验；角色和相对路径的 schema 限制继续保留。新增测试模拟同样的上游拒绝规则，确认含引号的契约不再以 enum 发送，也确认篡改契约仍会阻断派发。

本次兼容性修复通过替身回归及真实失败日志回放。随后已核对普通终端的真实探针成功记录：

```text
运行：20261214-200031-c_5s25he
结果：probe_passed
COORD exit=0，已捕获 turn.completed
新增真实会话：1
COORD thread：01a2746d-07d4-7bc3-9c05-4405d2f334d4
请求推理强度：medium
冻结契约 SHA-256：ba69c58611e7a5437a93ff87deb34d58eb6c6802496344ffb869fea04716f786
并行批次：0；后续八个任务未启动
```

普通终端随后已启动一次完整运行，核对结果如下：

```text
运行：20261214-202100-6b2gpr2t
北京时间：2026-12-14 20:21:00 至 20:22:26
新增真实会话：6（COORD + W1–W4 + AUDIT）
五路批次会话峰值：5
COORD：passed
W1 thread：01a27480-4b61-7a70-987e-af7f4947d583
W1 CLI exit=0；其中一条工具命令 exit=1
失败命令：python3 -B verify_checkout.py
异常：ModuleNotFoundError: No module named 'checkout'
结果：failed；其余四路 cancelled；INT、REVIEW、QA skipped
```

该记录证明五个独立会话曾同时活跃，完整流程仍未通过。根因是 Writer 任务书没有规定测试执行阶段，W1 提前运行依赖共享入口的集成测试。修复后已明确角色测试边界、提供四路模块测试命令并增加执行器复验，同时保留命令失败阻断门禁。新版观测器已回放本次原始记录并显示具体根因。

**本次阶段边界修复已通过 24 项自动化测试，真实模型完整九会话流程尚未重新验收。** 下一次在普通终端执行不带 `--probe-only` 的完整命令，使用新运行目录核对结果；原有失败目录保持不变。

测试入口：

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover \
  -s tests -p 'test_*.py' -v
```

此版手册位于项目可写目录。Doubao 中的原始 EXP-01 手册超出当前写入权限，没有覆盖；使用本文的 EXP-02 命令验证新的目标。
