# DeepSeek 接入与项目现状核查

**目标：** 将聊天主链路和辅助链路从 MiniMax 切换到 DeepSeek，保留现有 DashScope Embedding。

**方案：** `LLM_PROVIDER=deepseek` 使用独立的 `DEEPSEEK_*` 配置，经现有 ChatOpenAI 接口调用；显式关闭思考模式。空 Key 时回退到本地逻辑，禁止借用旧供应商凭据。

**范围：** 不改变用户已有 Milvus 修改，不重建集合，不修改业务数据。

- [x] 在 Settings 中加入 DeepSeek 配置与供应商选择。
- [x] 在主模型和 utility 工厂接入独立凭据，保持 Embedding 工厂原样。
- [x] 更新本地配置、配置示例、启动网络配置及 README。
- [x] 验证主模型、辅助模型、缺失 Key、与 Embedding 凭据隔离的行为。
- [x] 运行后端全量测试和前端测试、构建，记录已有失败。
- [x] 核查多 agent、RAG、Milvus 的接通状态与剩余工作。

**外部依赖：** DeepSeek Key 尚待用户在本地配置；实际 API 调用需待 Key 就绪后验证。

**接口依据：** https://api-docs.deepseek.com/zh-cn/（2026-10-18 查询，默认模型 `deepseek-flash`）。
