# LangSmith 接入过程博客设计

## 目标与范围

撰写一篇面向通用中文技术读者的博客草稿，只记录 Tongtong 接入 LangSmith Trace 的过程。文章不扩展介绍项目的其他业务功能或技术栈，也不公开任何 API Key、workspace 私密信息或真实业务数据。

文章按实践过程组织：接入动机、LangGraph 原生自动追踪方式、Agent/environment 配置、代码改动、启动与控制台验证、隐私和费用注意事项。清楚区分本地代码测试与远端 Trace 验证；已有 LangSmith Trace 截图可证明请求已到达控制台，但文章不声称验证了所有多轮 thread 行为。

## 读者与语气

- 读者：了解 Python 项目开发、但第一次接入 LangSmith 的开发者。
- 语气：第一人称项目实践记录，步骤具体，避免把 LangSmith 描写成 API 调试工具。
- 只讲这次 LangSmith 接入，不写通用项目介绍或其他功能的技术方案。

## 文章结构

1. 为什么给 LangGraph Agent 加 Trace，以及 Trace 和 Swagger/Postman 调试的区别。
2. 选择 LangGraph 原生自动追踪，不重复添加 `traceable` wrapper。
3. 配置 endpoint、Agent ID、environment、API Key 和 tracing 开关；强调密钥仅放本地被忽略的 `.env`。
4. 说明两项实现变化：Agent 路由与旧 Project 路由的切换、将会话 ID 作为 `thread_id` metadata。
5. 从本地启动 Tongtong、发送合成请求，到 LangSmith Agent 的 `local` 环境查看 Trace 和运行树。
6. 总结测试结果、隐私风险、验证边界以及 UI 的 Plus 标签不等于已订阅或已收费。

## 截图处理

文章保留三处明确截图位置及拍摄说明：

- Trace 总览和节点运行树；
- 选中图节点后查看 Input/Output；
- Trace/Attributes 中查看 `thread_id`。

不直接公开用户之前提供的 Trace 截图，因为其中可以展开 `current_user` 对象。等作者重新截取并确认没有姓名、账号、密钥、私有查询或内部文档后，再将图片放入博客资源目录并替换占位说明。截图中出现的模型名称或组织标识也应在发布前复核是否适合公开。

## 验收标准

- 正文只描述 LangSmith 接入的实际过程和相关操作，不偏离到项目其他能力。
- 配置值可复制，但 Key 使用占位符；所有测试输入都建议使用合成内容。
- 明确说明本地测试通过不等于远端验证；Trace 页面截图只作其实际展示的证据。
- 截图占位文字能够告诉读者应拍什么、如何脱敏。
- Markdown 结构清晰，可作为通用中文技术博客底稿继续润色发布。
