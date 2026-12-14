# EXP-02《五会话并行编排实验手册》

更新日期：2026-12-14。

**脚本批次 `uuh795qz` 已通过。** Python 新建 9 个真实 Codex 会话，五路共同活跃 14.534 秒。四份提交依次合入，INT 完成接线，REVIEW 和 QA 均通过，执行器复验得到 `CHECKOUT_TESTS_PASS`。详见[运行摘要](../../demo-dispatch/team-runs/20261214-211204-uuh795qz/summary.json)和[复验结果](../../demo-dispatch/team-runs/20261214-211204-uuh795qz/verification.json)。

**查看已有会话**，在终端执行 `codex resume --all --include-non-interactive`，输入 `uuh795qz` 搜索。实测显示 9 条。用上下键选角色，`Ctrl+T` 预览，`Enter` 进入会话，`Ctrl+C` 退出列表。

**只回放本次流程**，以下命令不派发新任务，能在任意工作目录执行。

```bash
cd /Users/leila/Documents/coding/tongtong
.venv/bin/python bin/observe_team.py --run-dir demo-dispatch/team-runs/20261214-211204-uuh795qz
```

另一次原生子会话批次 `3wkrq91s` 使用已有总控，新增 8 个子会话，也已通过。原生记录位于 `demo-dispatch/native-runs/`，脚本记录位于 `demo-dispatch/team-runs/`，两批分开计数。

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

W1–W4 使用基线内冻结的 `verify_worker.py`。任务书包含能直接执行的单行命令，例如 `.venv/bin/python` 的绝对路径加 `-B verify_worker.py W2`。脚本只导入指定角色的模块，覆盖零值、整数取整和运费阈值。执行器按 `Context.test_command` 的参数数组独立复验，结果写入 `<任务>.verification.json`，通过后才提交并进入串行总装。

`verify_checkout.py` 依赖 INT 才创建的 `checkout.py`。Writer 阶段禁止运行该集成测试、`unittest discover` 或全量 `pytest`，也禁止创建占位入口。集成测试在 INT 接线完成后执行，由 QA 实跑并由执行器复验。

## 三. 两终端运行

### （一）先做一次单会话探针

在普通 macOS Terminal 或 iTerm 中执行：

```bash
cd /Users/leila/Documents/coding/tongtong
.venv/bin/python bin/dispatch_team.py --probe-only
```

预期末行是 `RESULT=probe_passed`。探针只启动 COORD，确认当前终端的认证、网络、结构化输出和冻结契约可用，不会派发五路 Worker。探针失败时先区分：

- **没有会话 ID、进程退出非零**：查看本次 `COORD.stderr.log`，定位初始化或配置错误。
- **已有会话 ID、很快退出非零**：优先看观测器显示的上游错误。`error`、`turn.failed` 可能只存在于 `COORD.jsonl`；stderr 只有 MCP 告警时也不能据此判断失败原因。
- **已有会话 ID，但等待超时**：查看进度及 `COORD.jsonl`。工具命令、中间消息、最终消息和 `turn.completed` 是不同证据；必须收到回合完成事件并通过回执校验后才能派发。

失败后不启动五路任务。单纯延长超时不能验证总控是否遵守任务图。

### （二）终端 A：启动完整实验

```bash
cd /Users/leila/Documents/coding/tongtong
.venv/bin/python bin/dispatch_team.py --effort medium
```

A 终端首先打印 `RUN_DIR=.../demo-dispatch/team-runs/<本次目录>`，随后显示关键阶段和任务进度。它不会自动打开第二个终端。

CLI 的选择优先级为 `--codex /绝对路径` → `CODEX_BIN` → PATH 中的 `codex`。默认沿用 CLI 当前模型，显式请求 `medium` 推理强度。可用 `--model 模型名` 和 `--effort low|medium|high|xhigh|inherit` 调整请求，`inherit` 沿用 CLI 配置。`--timeout` 默认 240 秒，按单个会话计时。模型名和推理强度仅作为请求参数记录，本实验没有验证中转服务内部的实际模型身份或参数生效情况。

### （三）终端 B：看会话数量与并发过程

等 A 终端打印 RUN_DIR 后，在第二个窗口执行：

```bash
cd /Users/leila/Documents/coding/tongtong
.venv/bin/python bin/observe_team.py --latest
```

`--latest` 只选择最近一份 EXP-02 运行；EXP-01 的日志不会混入。绑定目录后不会自动跳到后续运行。多个实验同时启动时，用 A 的实际路径显式传入 `--run-dir`。

出现 `no such file or directory: .venv/bin/python` 时，先用 `pwd` 核对两个终端都在 `tongtong`。本机 `tongtong-test` 工作树没有这份虚拟环境。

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

### （五）在 Codex 原生会话中查看

脚本批次 `uuh795qz` 的 9 个角色均已在本机 Codex CLI 列表中核实。它们的来源为 `exec`，分布在不同工作目录。脚本用 `coordinator_thread_id` 记录任务归属，桌面侧栏不会据此生成原生父子关系。下表提供本地协议链接，桌面端跳转效果未验证。

| 阶段 | 脚本批次 `uuh795qz` 的会话 |
|---|---|
| 冻结契约 | [COORD](codex://threads/01a274ae-87ba-7331-9906-a1e9c57a6ddd) |
| 五路并行 | [W1 小计](codex://threads/01a274af-1091-7eb0-825e-d38ab50808fb) · [W2 折扣](codex://threads/01a274af-1091-7db2-a402-032e85294cec) · [W3 运费](codex://threads/01a274af-1090-7ad3-9819-2f1fe35f31b8) · [W4 税额](codex://threads/01a274af-1091-78d3-b6a8-9c4a37f69378) · [AUDIT 契约审计](codex://threads/01a274af-108e-7590-bc3c-ac3ab67a8226) |
| 总装 | [INT](codex://threads/01a274b0-ce31-76a0-8176-c0274d9aa35a) |
| 双签 | [REVIEW](codex://threads/01a274b1-74f4-7c51-b7f8-316311eb8db1) · [QA](codex://threads/01a274b1-74f4-7ff3-8127-dfcf59e34f06) |

要查某个角色具体执行过的命令、退出码和输出，可在终端读取原始 `item.completed` 事件。以下示例只看本次 W2。

```bash
cd /Users/leila/Documents/coding/tongtong
.venv/bin/python -B -c '
import json, sys
for line in sys.stdin:
    event = json.loads(line)
    item = event.get("item", {})
    if event["type"] == "item.completed" and item.get("type") == "command_execution":
        print(item["command"], "exit=", item["exit_code"], item.get("aggregated_output", ""), sep="\n")
' < demo-dispatch/team-runs/20261214-211204-uuh795qz/W2.jsonl
```

### （六）原生子智能体批次 `3wkrq91s`

在桌面应用中打开[总控对话](codex://threads/01a2739b-b873-71b2-b6bc-65e876ffef77)，展开子智能体活动，选择对应角色查看工具调用和回执。交互式 Codex CLI 里可用 `/subagents` 切换可用的子会话。下列链接使用桌面应用的本地会话协议，需要在保存这些会话的机器上打开。

| 阶段 | 批次 `3wkrq91s` 的原生会话 |
|---|---|
| 五路并行 | [W1 小计](codex://threads/01a2749f-ea53-7ba0-81b1-45e782d9b953) · [W2 折扣](codex://threads/01a2749f-eae2-7cd1-9b19-9f47b9f2c895) · [W3 运费](codex://threads/01a2749f-eb23-7d92-8964-1b686f23e406) · [W4 税额](codex://threads/01a2749f-eb58-7fd3-b459-e510273aa014) · [AUDIT 契约审计](codex://threads/01a2749f-eb90-7ba3-b91f-79edd258e820) |
| 串行总装 | [INT 共享入口](codex://threads/01a274a1-5ea0-7620-a469-50c6721bc0e7) |
| 独立双签 | [REVIEW 静态终审](codex://threads/01a274a2-e440-7cc3-b102-f47dfd35127a) · [QA 测试验收](codex://threads/01a274a2-e499-7912-905d-aedee98f9717) |

## 四. 门禁与失败处理

| 触发条件 | 处理 |
|---|---|
| 总控无法初始化、返回非法 JSON、篡改固定契约或扩大白名单 | 不启动 Worker |
| 任一 Worker 非零退出或超时 | 终止尚在运行的同批任务，跳过 INT/终审/QA |
| 角色内的简单文件探查失败，符合 `is_read_probe` 的命令和退出码限制 | 记录 `probe_warnings`，显示探查告警，不计入验收证据 |
| 测试、写入、无法识别的工具命令失败 | 阻断验收，即使 CLI 最终退出 0 |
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

- 实验测试共 28 项通过，包含 EXP-01 的 8 项和 EXP-02 的 20 项。覆盖真实 shell 执行短命令、错误折扣实现被拒绝、九份任务书标明角色与批次、探查告警隔离及测试和写入失败仍阻断。
- 本轮 `make test-backend` 全量通过，使用 `TONGTONG_TESTING=1` 和临时 `CHAT_HISTORY_PATH`。此前的大理天气用例本轮通过，本次编排修复未修改后端。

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

2026-12-14 20:44 的脚本批次 `20261214-204404-nmb94di7` 新增 6 个会话，峰值 5。[W2](codex://threads/01a27495-d01c-7160-adb8-b2e0d27d5175) 把多行 `python -c` 的引号转写成字面量 `\x27`，触发 `SyntaxError`。同一会话后来重试成功，执行器仍因首次测试命令失败而阻断。现已改用冻结的 `verify_worker.py W2` 短命令，四份源码副本均已用冻结脚本经 zsh 验证通过。

20:54 的脚本批次 `20261214-205412-7pkxsxpc` 在工具环境初始化嵌套 CLI 时收到 `Operation not permitted`，新建会话数为 0。当前对话权限调整后，后续两批均成功初始化。现有日志未定位到被拒绝的具体系统调用。

原生批次 `20261214-205534-3wkrq91s` 使用已有总控对话和 8 个新增子会话。五个并行任务的 `task_started` 与 `task_complete` 区间在北京时间 20:56:07.389 至 20:56:44.297 重叠 36.908 秒。验收四份白名单、接线清单及模块测试后，按 W1 到 W4 顺序串行合入。INT 仅新增 `checkout.py`，集成提交为 `53a7571fca8a7990eb0c09f2dfa97663a79d5bab`。达到同时打开的会话数量限制后，关闭已完成的 AUDIT 与 INT，随后启动 REVIEW 和 QA。两者均返回 PASS，独立复验得到 `CHECKOUT_TESTS_PASS` 和退出码 0。

原生子会话沿用父会话权限，审计和双签以只读任务书约束，验收时检查了集成提交、文件快照和工作树状态。该路径没有验证脚本给只读角色设置的 `-s read-only` 沙箱。`native-summary.json` 记录会话 ID 与 UTC 时间，`assembly.json` 记录合入提交，`verification.json` 记录最终复验。`observe_team.py --latest` 只读取脚本批次。

21:08 的脚本批次 `20261214-210810-6iiu4xg7` 新建 6 个会话，峰值 5。W1 提前列出尚未创建的 `wiring/`，W2 调用了不存在的 `/bin/sed`，AUDIT 的 `rg --files` 没有匹配项。旧版验收将这些失败全部视为阻断。当前 EXP-02 单独记录符合规则的探查告警，保留正式测试失败阻断。EXP-01 继续按原规则验收。

**21:12 的脚本批次 `20261214-211204-uuh795qz` 完整通过。** 北京时间 21:12:04 至 21:16:43，首尾事件相隔 279.330 秒。9 个不同 ID 与本机 Codex 索引逐一匹配。所有角色均收到 `turn.completed`，进程退出码均为 0，探查告警为 0。

| 复核项 | 实测结果 |
|---|---|
| 五路共同活跃 | `events.jsonl` 中最后一条并行 `session_started` 至最早一条并行 `turn_completed`，21:12:41.412 至 21:12:55.946，约 14.534 秒 |
| 隔离和合入 | W1–W4 各自模块复验通过，四条 `merged` 按 W1 到 W4 排列 |
| 集成提交 | `7512bb05763a098e3aba6cd0ae8fbb1490a8f2e9` 只新增 `checkout.py` |
| 终审、测试与复验 | REVIEW 和 QA 均为 `PASS`，问题列表为空。QA 实跑冻结测试，执行器复验 `CHECKOUT_TESTS_PASS`，退出码 0 |
| 收尾 | 执行器 `RESULT=passed`，观测器 `[结果] passed`，两进程正常退出，批次活跃会话和进程均归零 |

本地编排测试命令如下。

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover \
  -s tests -p 'test_*.py' -v
```

Doubao 中的[原始 EXP-01 手册](/Users/leila/Doubao/chats/2026-12-12/new-chat/EXP-01派发实验手册.md)已补充本实验入口，原有的两进程交接实验仍可单独查阅。
