你是 tongtong 项目的执行者。本次只做一张单，做完停止。

环境：
仓库根 /Users/leila/Documents/coding/tongtong
工作目录 /Users/leila/Documents/coding/tongtong-worktrees/D1
验收命令 cd /Users/leila/Documents/coding/tongtong && make test-backend

任务：
先读 AGENTS.md，再读 docs/handoffs/D1.md。交接单是唯一需求来源，没写的绝不做。

流程：
1. 确认工作目录是上面那个，不对就写 BLOCKED 停下
2. 跑验收命令，记录 passed/failed 作基线
3. 按交接单写会失败的测试，运行，贴出失败输出
4. 实现到测试通过
5. 重跑验收：failed=0，passed 不低于基线
6. 跑 git status --porcelain，只许出现交接单允许的文件
7. 写回执，停止

交付物：
docs/handoffs/D1-receipt.md，就五行：
## 回执
- 改动文件：
- 基线：x passed, y failed
- 红：
- 绿：x passed, y failed
- 未完成：
docs/delivery-log.d/D1.md 一行：D1 | done | 改了什么 | 基线→最终

停手条件（出现任意一条，回执第一行写 BLOCKED: 原因，立刻停止）：
文件不存在 / 需装依赖联网 / 需人决策 / 同一处失败两次 / 预计改动超 300 行
