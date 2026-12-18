## MemoHub

当用户在本仓库继续 MemoHub 或请求恢复 MemoHub 记忆时，按 [.agents/skills/agent-memory/SKILL.md](.agents/skills/agent-memory/SKILL.md) 读取已发布的项目摘要。仅在用户指定任务时补读对应任务。核对工作区后在当前对话接续。其他项目不触发。禁止读取 Private 或自动发布。

这条规则面向 Codex 等读取 `AGENTS.md` 的工具。Claude Code 也应读取 `CLAUDE.md` 引入的本文件，再按上述 Skill 操作。
