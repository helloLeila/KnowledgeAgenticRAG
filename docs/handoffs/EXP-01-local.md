# EXP-01《派发实验手册》（本地更新版）

当前要验证“五个会话并发、四路 Worktree、串行总装与独立双签”时，使用 [EXP-02 团队编排实验手册](EXP-02-team.md)。本文保留为两个串行会话的文件交接实验，不作为团队编排通过的证据。

更新日期：2026-12-14。本版使用 Python 编排器和简洁观测器，替代旧手册中的模型总控派发与原始 JSONL 观测命令。

**置信度：高。2026 年 12 月 14 日 16:26–16:27 已完成一次真实成功运行：T1、T2 均退出 0，两个会话 ID 不同，T2 读到了 T1 写入的随机标记。**

本文是仓库内的实验操作手册；后续操作以本文命令为准。

## 一. 两个终端怎么配合

终端 A 负责启动编排器，终端 B 只负责观察。编排器不会自动打开第二个终端，也不会把原始 JSONL 直接刷到屏幕；原始日志保存在运行目录，B 终端使用简洁观测器读取关键事件。

### （一）终端 A：启动编排

```bash
cd <仓库根目录>
.venv/bin/python bin/dispatch_exp01.py
```

A 终端会先打印：

```text
RUN_DIR=<仓库根目录>/demo-dispatch/runs/<本次运行目录>
```

A 终端后续只显示 `T1: starting`、`T1: passed`、`T2: starting` 等阶段状态。保留这个窗口，让它继续运行。

### （二）终端 B：实时观测

在 A 终端打印 `RUN_DIR` 后，打开第二个 Terminal 窗口，执行：

```bash
cd <仓库根目录>
.venv/bin/python bin/observe_exp01.py \
  --latest
```

只启动一次实验时，`--latest` 会绑定最近的运行目录；绑定后不会自动切换到后续实验。B 终端只显示状态变化和关键事件，默认过滤已知配置告警、重复回答和原始 JSON：

```text
[状态] 运行中 | T1 运行中 | T2 等待
[T1] 会话已建立
[T1] 文件已更新：a.txt
[状态] 运行中 | T1 通过 | T2 运行中
[T2] 会话已建立
[T2] 命令完成：cat artifact（退出码 0）
[T2] 内容：hello exp01-...
[状态] 通过 | T1 通过 | T2 通过
[结果] 通过（passed）
```

状态变化较快时，中间状态可能在两次轮询之间经过；已落盘的关键事件仍会补读。观测器启动得晚，也会回放该次运行已有事件。

任务结束后观测器会自动退出。手动停止观测按 B 终端的 `Ctrl+C`，A 终端中的编排任务继续运行。A 终端按 `Ctrl+C` 会中断执行任务。

### （三）观察指定运行与故障排查

有多个实验并行时，复制 A 终端 `RUN_DIR=` 后面的实际路径，显式传给 `--run-dir`。下面命令回放已成功的那一次：

```bash
.venv/bin/python bin/observe_exp01.py \
  --run-dir demo-dispatch/runs/20261214-162642-lbk8hxa5
```

需要查看配置告警与子任务完整会话 ID、最终回答时，使用：

```bash
.venv/bin/python bin/observe_exp01.py --latest --diagnostics
```

失败时观测器会显示失败原因和对应 stderr 文件路径。观测器仅读取文件，不会重新派发任务。

原始证据仍保存在该 `RUN_DIR`：

| 文件 | 用途 |
|---|---|
| `summary.json` | 编排状态、退出码、PID、thread ID |
| `T1.jsonl` / `T2.jsonl` | Codex 原始 JSONL 事件流，排查问题时查看 |
| `T1.stderr.log` / `T2.stderr.log` | CLI 警告和错误，平时不用看 |
| `T1.last.md` / `T2.last.md` | 两个子任务的最终回执 |
| `a.txt` | T1 写入、T2 读取的交接文件 |

先启动 A，再启动 B。若 B 在 A 启动前运行，它可能回放上一次已结束的实验并退出；这时在新实验启动后重新运行 B 命令即可。

## 二. 手写编排的结构

新增入口：`bin/dispatch_exp01.py`，只用 Python 标准库，调用现有 Codex CLI。

```text
普通终端启动 Python 编排器
  → 创建独立 run 目录，记录 pending
  → 启动 T1 独立 codex exec，记录 PID
  → 验收退出码、thread.started、turn.completed、a.txt 内容
  → T1 passed 才启动 T2 独立 codex exec
  → 验收退出码、完成事件、读取命令输出、最终回执、不同 thread ID
  → summary.json 记录 passed；程序退出 0

任一步失败 → 记录失败阶段 → 后继 pending 任务 skipped → 程序退出非零
单个任务超时 / Ctrl+C → 结束该任务进程组并回收
```

每次实验使用新的随机标记 `hello exp01-...`。只有 T1 提示词包含该标记，T2 提示词仅包含产物路径。编排器验收内容，但不创建 `a.txt`。

每次运行的目录独立，旧日志和旧产物保留。stdout JSONL 与 stderr 分开保存。脚本不修改全局 Codex 配置，不新增包依赖。

运行证据不构成文件访问的安全隔离：两个任务仍能访问工作区；任务间只通过指定产物交接是本实验的执行约定。

## 三. 运行与验收说明

脚本依次选用 `--codex` 指定的路径、`CODEX_BIN` 环境变量、PATH 中的 `codex`。单任务超时默认 240 秒，继承终端已有网络及认证环境。以下设置仅适用于当前终端确实需要本地代理且 7897 端口可用的情况。

```bash
export https_proxy=http://127.0.0.1:7897
export http_proxy=http://127.0.0.1:7897
```

可显式选择 PATH 中的另一份 CLI，保留其参数兼容性风险：

```bash
.venv/bin/python bin/dispatch_exp01.py --codex "$(command -v codex)"
```

本机读取到的版本：应用内 CLI 为 `0.177.1`，PATH 中 CLI 为 `0.177.4`。

A 终端的预期输出：

```text
RUN_DIR=.../demo-dispatch/runs/<本次目录>
T1: starting
T1: passed (process + events + artifact)
T2: starting
T2: passed (process + events + receipt + distinct thread)
SUMMARY=.../summary.json
```

成功标准为：A 终端程序退出 0，`summary.json` 的总状态及 T1/T2 状态均为 `passed`，B 终端显示 `[结果] 通过（passed）`。失败时先看 B 的原因说明和诊断文件路径，再按 `stage` 查看对应任务的 `.stderr.log` 或 `.jsonl`。

本实验的两个子任务通常需要几十秒。模型思考期间没有新事件，B 窗口会维持“运行中”。单个任务达到 240 秒仍未结束时，编排器终止本次任务进程组、记录失败，并跳过尚未启动的任务。

重新实验时直接重跑 A 命令，再重跑 B 命令。每次自动生成新目录，无需删除旧日志或重新创建观察器，也无需切换分支、stash 或提交已有修改。

## 四. 已验证的运行记录

以下时间均为北京时间，日期为 2026-12-14。

| 记录 | 时间 | 证据 | 判断 |
|---|---|---|---|
| 旧模型总控 | 15:31–15:33 | `demo-dispatch/dispatcher.log`：子 Codex 初始化权限错误；T2 未启动 | 初始化失败 |
| 较早的两个执行任务 | 16:10–16:12 | 根目录 `T1.jsonl` 写入 `hello`，`T2.jsonl` 的 `cat` 返回 `hello` | 文件交接成功；未独立记录外层退出码 |
| 新编排器在当前工具环境尝试 | 16:18 | `runs/20261214-161813-4ajjbeqd/summary.json`：T1 exit=1，T2 skipped | 初始化失败，后继正确跳过 |
| 新编排器完整真实运行 | 16:26–16:27 | `runs/20261214-162642-lbk8hxa5/summary.json`：总状态 passed；T1/T2 exit=0 | 完整流程通过 |

成功运行的会话 ID：

- T1：`01a273a9-456e-7322-ae3d-ef15dad04e90`，进程 15989，约 35.7 秒。
- T2：`01a273a9-d056-71d0-bef6-723ff3356607`，进程 17598，约 30.8 秒。
- T2 的读取命令输出与回执均为 `hello exp01-d289100de517484eaf2b5d2489bef26d`。

初始化权限错误对应的具体路径、IPC 或系统调用仍未知；单凭这段日志不能认定只涉及 `~/.codex`，也不能直接推导 DNS 或第二层沙箱问题。

## 五. 原手册需要纠正的判断

| 问题 | 修正依据 |
|---|---|
| 正文改成终端派发，附录 A.2 仍运行总控 `prompt.md` | 附录会重新进入旧的模型总控派发路径 |
| 把 531 / 3000 字节当成成败标准 | 字节数随告警、版本和任务变化；应验收结构化事件与产物 |
| 用 `.payload.type=="function_call"` 查询 `--json` 输出 | 本机 exec 日志使用顶层 `type` 和 `item.type`；原查询与实际格式不匹配 |
| 用 `PPID != 1` 认定父进程一定是总控 Codex | 必须核对具体父进程；父进程也可能是 shell 或 Python |
| 根据 `.stamp` 数所有新会话 | 会混入其他任务；直接记录本次任务的 `thread_id` |
| 声称 `HTTP=000` 必然是 DNS | 必须结合 curl 退出码及解析、连接、TLS 的分阶段证据 |
| 把长提示词认定为此前所有失败的根因 | 当前明确失败证据是初始化权限拒绝，没有证据证明统一归因于提示词长度 |

## 六. 进入 D1 前的独立阻塞

- `bin/dispatch.sh` 尚不存在，原手册引用的是待实现入口。
- `bin/prompt.md` 引用 `AGENTS.md`，磁盘实际文件名为 `AGENT.md`。
- `tongtong-worktrees/D1` 尚不存在。
- `bin/prompt.md` 要求在 D1 工作树改代码，却回主仓库跑测试；这无法验收工作树中的修改。
- D1 交接单禁止修改 `docs/`，又要求写回执；应在允许范围中明确回执路径。
- 全量 `make test-backend` 本轮失败于 `backend/tests/test_web_search_node.py:169`，用例名为 `test_weather_query_with_dali_city_name_does_not_require_ip`。没有修改该测试或业务代码。其样例天气日期写死为 2026-05-18，具体失败成因未进一步验证。

## 七. 本地检查

编排器和观测器的测试入口：

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover \
  -s tests -p 'test_*exp01.py' -v
```

编排测试使用假 CLI 独立进程，验证成功、失败即停、超时、文件/回执验收和运行目录隔离。观测测试验证半行 JSON 续读、避免重复事件、告警过滤、已结束任务自动退出和初始化失败的 stderr 提示。

后续接入 Orca 时，保留任务依赖、输入产物、验收规则、状态记录和简洁观测输出，再替换派发执行器。当前迁移基线是 `20261214-162642-lbk8hxa5` 这次完整 `passed` 运行。
