# 后端代码详细设计

> 本文档面向：想读懂这个项目后端代码的人，或想复用这套架构的人。
> 要求：看完能给别人讲清楚，能自己动手跑通，知道哪里能举一反三。

---

## 一、文档导读

### 1.1 本文档分几部分

本文档共 11 个部分：

| 部分 | 内容 | 页数占比 |
|---|---|---|
| 一、文档导读 | 你现在看的，告诉你该先看哪 | 5% |
| 二、技术栈全景 | 每个库是干什么的，官方怎么定位它 | 10% |
| 三、Python 语法特性 | 这个项目用了哪些语法，为什么用 | 8% |
| 四、目录结构与数据流 | 代码怎么组织的，请求进来怎么走 | 7% |
| 五、核心基础设施层（core） | 配置、数据库、LLM、安全、流式 | **20%** |
| 六、LangGraph 工作流编排 | 整个对话怎么一步一步流转的 | **15%** |
| 七、RAG 检索链路 | 知识库从查询到答案的完整流程 | **15%** |
| 八、各模块详细设计 | chains、nodes、services、api 逐个讲 | 12% |
| 九、如何跑通 | 从零启动，每一步命令 | 3% |
| 十、已知坑与解决方案 | 踩过的坑，怎么避 | 3% |
| 十一、20 个 commit 拆分 | 如果要重写，按什么顺序拆 | 2% |

### 1.2 哪部分最重要（必读）

**如果你是第一次看这个项目，按这个顺序读：**

1. **先读"四、目录结构与数据流"**（10 分钟）——知道代码怎么组织的
2. **再读"五、核心基础设施层"里的 `config.py` 和 `lifespan.py`**（15 分钟）——知道项目怎么启动的
3. **然后读"六、LangGraph 工作流编排"**（20 分钟）——知道一次对话请求进来后怎么走
4. **最后读"七、RAG 检索链路"**（15 分钟）——知道知识库问答是怎么工作的

**为什么这三部分最重要：**
- `core` 是地基，所有业务代码都依赖它。`config.py` 决定了项目从哪读配置，`lifespan.py` 决定了启动时初始化什么。
- LangGraph 编排是业务核心，没有这个，你根本不知道一次对话请求后端在干什么。
- RAG 链路是这个项目的核心竞争力，也是代码量最大、最容易出问题的地方。

### 1.3 哪些可以举一反三（复用到其他项目）

| 设计 | 复用场景 |
|---|---|
| `pydantic-settings` 配置中心模式 | 任何需要 `.env` + 环境变量的 Python 项目 |
| `FastAPI` + `lifespan` 生命周期管理 | 任何 FastAPI 项目，启动时初始化数据库/缓存 |
| 双模型策略（主模型 + utility 模型） | 任何 LLM 项目，高频小任务用便宜模型 |
| LangGraph 节点编排 + `_with_status` 包装 | 任何需要多步骤 AI 工作流的项目 |
| SSE 流式输出协议（`SSEStreamer`） | 任何需要"打字效果"的 AI 应用 |
| 本地关键词 fast-path + LLM fallback | 任何需要意图分类的系统 |
| 三层检索 fallback（rewrite → upscale → HyDE） | 任何 RAG 项目 |
| ACL 权限过滤（VisibilityScope + AccessPolicy） | 任何需要数据权限控制的系统 |

---

## 二、技术栈全景

### 2.1 Web 框架层

| 库 | 版本 | 官方定位 | 在这个项目里干什么 |
|---|---|---|---|
| **FastAPI** | 0.136.1 | 高性能 Web 框架，基于 Starlette 和 Pydantic | 提供 HTTP 接口、自动 OpenAPI 文档、依赖注入 |
| **uvicorn[standard]** | 0.46.0 | ASGI 服务器 | 运行 FastAPI 应用，支持 HTTP/1.1 和 WebSocket |
| **python-multipart** | 0.0.27 | 解析 multipart/form-data | 处理文件上传 |
| **httpx** | 0.28.1 | 下一代 HTTP 客户端 | 调用外部 API（Bocha 搜索、商旅 API） |
| **socksio** | 1.0.0 | SOCKS 代理支持 | httpx 走代理时需要 |

**FastAPI 的核心特性（这个项目用到了）：**
- **自动 API 文档**：访问 `/docs` 自动出 Swagger UI，`/redoc` 出 ReDoc。这个项目没开（可能生产环境关掉了）。
- **依赖注入**：通过 `Depends()` 把认证、数据库连接等注入到路由函数里。
- **原生异步**：路由函数可以直接写 `async def`，底层用 `asyncio` 调度。

**安装命令：**

```bash
pip install fastapi==0.136.1 uvicorn[standard]==0.46.0
pip install httpx==0.28.1 socksio==1.0.0 python-multipart==0.0.27
```

**版本兼容性注意：**
- FastAPI 0.136.x 要求 Pydantic 2.x，不能用 Pydantic 1.x。
- `uvicorn[standard]` 包含 `uvloop`（Cython 实现的事件循环）和 `websockets` 库，性能比标准 `uvicorn` 好。
- httpx 0.28+ 改了一些内部 API，如果后续升级要注意 `Client` 的关闭方式。

**为什么选 FastAPI（不选 Django/Flask/Spring Boot）：**

| 维度 | FastAPI | Django | Flask | Spring Boot |
|---|---|---|---|---|
| **异步原生支持** | 是，`async def` 直接可用 | 3.1+ 支持但不彻底 | 需额外插件 | 是，`CompletableFuture` / Virtual Threads |
| **自动 API 文档** | 自动生成 OpenAPI/Swagger | 需 drf-yasg 等插件 | 需 flasgger 等插件 | 需 springdoc-openapi |
| **类型校验** | Pydantic 集成，自动校验请求体 | 需手动写 forms/serializers | 需 marshmallow 等 | Bean Validation |
| **性能（benchmark）** | 约 18k req/s | 约 2k req/s | 约 5k req/s | 约 15k req/s |
| **生态成熟度** | 较新但增长快 | 极成熟，插件多 | 轻量，扩展多 | 极成熟，企业首选 |
| **启动速度** | 秒级 | 秒级 | 秒级 | 10秒+ |
| **Python 学习曲线** | 中 | 高（概念多） | 低 | N/A（Java） |

**设计思路：** 这个项目核心是 AI 对话，IO 密集型（等 LLM 返回），需要原生异步。FastAPI 的 `async` + `Pydantic` 组合最贴合。Django 太重，Flask 异步弱，Spring Boot 需要维护两套语言栈。

**官方文档**：https://fastapi.tiangolo.com/

### 2.2 AI / LLM 层

| 库 | 版本 | 官方定位 | 在这个项目里干什么 |
|---|---|---|---|
| **openai** | 2.35.0 | OpenAI 官方 Python SDK | 直接调用 OpenAI API |
| **langchain** | 1.2.17 | 开发 LLM 应用的框架 | 提供链式调用抽象（`prompt \| llm \| parser`） |
| **langchain-openai** | 1.2.1 | LangChain 的 OpenAI 集成 | `ChatOpenAI` 类封装 OpenAI 聊天模型 |
| **langchain-anthropic** | 1.2.0 | LangChain 的 Anthropic 集成 | `ChatAnthropic` 类封装 Claude 模型 |
| **langchain-community** | 0.4.1 | LangChain 社区组件 | 各种第三方集成 |
| **langchain-milvus** | 0.3.3 | LangChain 的 Milvus 集成 | 向量存储封装 |
| **langgraph** | 1.1.10 | 构建有状态、多智能体应用的框架 | 编排对话工作流（节点、边、条件路由） |
| **langsmith** | 0.8.1 | LLM 应用可观测性平台 | 追踪每次 LLM 调用的输入输出 |
| **tiktoken** | 0.12.0 | OpenAI 的 tokenizer | 计算文本 token 数，用于切块 |

**LangChain 的核心概念（官方术语）：**
- **Chain（链）**：把多个组件串起来，比如 `prompt \| llm \| parser`。`|` 是 LangChain 的管道操作符。
- **PromptTemplate**：提示词模板，支持变量替换。
- **OutputParser**：把 LLM 的输出字符串解析成结构化数据（比如 JSON → Pydantic 对象）。
- **BaseChatModel**：聊天模型的抽象基类，`ChatOpenAI` 和 `ChatAnthropic` 都是它的子类。

**LangGraph 的核心概念（官方术语）：**
- **StateGraph**：状态图，定义节点和边。
- **Node（节点）**：一个处理步骤，比如"意图分类""检索知识库"。
- **Edge（边）**：节点之间的连接。
- **Conditional Edge（条件边）**：根据状态决定走哪条路，比如"检索结果够吗？够→生成，不够→联网搜索"。
- **State（状态）**：整个图共享的数据字典，每个节点读写这个字典。
- **Checkpointer**：状态持久化，支持断点续传。

**LangChain 生态关系图：**

```
langchain (核心框架)
    ├── langchain-core (基础抽象：BaseChatModel、PromptTemplate、OutputParser)
    ├── langchain-openai (OpenAI 集成)
    ├── langchain-anthropic (Anthropic 集成)
    ├── langchain-milvus (Milvus 向量存储集成)
    ├── langchain-community (社区组件)
    └── langgraph (工作流编排，依赖 langchain-core)
```

**版本兼容性：**
- `langchain` 1.x 和 `langchain-core` 0.3.x 是配套版本，不能混用不同大版本。
- `langchain-openai` 1.2.x 要求 `openai` SDK 1.x，不能用 openai 0.x。
- `langchain-milvus` 0.3.x 要求 `pymilvus` 2.4+，这个项目用的是 2.6.12。
- `langgraph` 1.1.x 要求 `langchain-core` 0.3.x。

**安装命令：**

```bash
pip install langchain==1.2.17 langchain-core
pip install langchain-openai==1.2.1 langchain-anthropic==1.2.0
pip install langchain-milvus==0.3.3 langchain-community==0.4.1
pip install langgraph==1.1.10 langsmith==0.8.1
pip install openai==2.35.0 tiktoken==0.12.0
```

**为什么选 LangChain + LangGraph（不选 LlamaIndex / 原生 API / Dify）：**

| 维度 | LangChain + LangGraph | LlamaIndex | 原生 OpenAI SDK | Dify |
|---|---|---|---|---|
| **抽象层次** | 中等（Chain + Graph 编排） | 高（专注 RAG 索引） | 低（直接调 API） | 高（低代码平台） |
| **工作流编排** | LangGraph 支持循环、条件分支 | 支持，但偏 RAG 场景 | 无，需自研 | 可视化编排 |
| **多模型切换** | 一行代码换供应商 | 支持 | 每个供应商写一套 | 配置界面切换 |
| **生态插件** | 极丰富（100+ 集成） | 丰富（专注数据加载） | 无 | 中等 |
| **学习曲线** | 中（概念多但文档全） | 中 | 低 | 低 |
| **可控性** | 高（代码级控制） | 高 | 最高 | 中（受平台限制） |
| **适用场景** | 复杂多步骤 AI 应用 | 知识库问答 | 简单调用 | 快速原型 |

**设计思路：** 这个项目需要意图分类 → 权限检查 → 检索 → 评估 → 可能重试的复杂工作流，LangGraph 的 StateGraph + Conditional Edge 是最贴合的。LlamaIndex 更偏数据索引，原生 SDK 需要自己写状态机，Dify 适合快速搭 demo 但不够灵活。

**官方文档**：
- LangChain: https://python.langchain.com/docs/introduction/
- LangGraph: https://langchain-ai.github.io/langgraph/concepts/

### 2.3 数据层

| 库 | 版本 | 官方定位 | 在这个项目里干什么 |
|---|---|---|---|
| **pydantic** | 2.13.4 | 数据验证库，使用 Python 类型提示 | 定义数据模型、自动校验、序列化 |
| **pydantic-settings** | 2.14.0 | 管理 Pydantic 设置 | 从 `.env` 和环境变量读取配置 |
| **sqlalchemy** | 2.0.49 | SQL 工具包和 ORM | 连接数据库（PostgreSQL/SQLite），执行 SQL |
| **psycopg[binary]** | 3.3.4 | PostgreSQL 的 Python 驱动 | SQLAlchemy 连 PostgreSQL 时用 |
| **redis** | 7.4.0 | Redis 的 Python 客户端 | 缓存、会话存储 |
| **pymilvus** | 2.6.12 | Milvus 向量数据库的 Python SDK | 向量相似度搜索 |
| **unstructured** | 0.22.27 | 非结构化数据解析 | 解析 PDF/Word 等文档 |

**Pydantic 的核心特性：**
- **类型校验**：定义 `app_port: int`，如果传入 `"abc"` 直接报错。
- **自动转换**：`"8000"`（字符串）→ `8000`（整数）。
- **序列化**：`model_dump()` 转字典，`model_dump_json()` 转 JSON 字符串。

**SQLAlchemy 2.0 的核心变化（和 1.x 的区别）：**
- 全面支持 `asyncio`，`create_async_engine` + `AsyncSession`。
- 这个项目用的是同步模式（`create_engine`），因为 SQLite 的异步支持有限。
- `future=True` 参数开启 2.0 风格 API。

**安装命令：**

```bash
pip install pydantic==2.13.4 pydantic-settings==2.14.0
pip install sqlalchemy==2.0.49 psycopg[binary]==3.3.4
pip install redis==7.4.0
pip install pymilvus==2.6.12
pip install unstructured==0.22.27
```

**数据库连接示例：**

```python
# SQLite（本地开发）
from sqlalchemy import create_engine
engine = create_engine("sqlite:///./business_demo.db", future=True)

# PostgreSQL（生产环境）
engine = create_engine(
    "postgresql+psycopg://user:pass@localhost:5432/db",
    future=True,
    pool_pre_ping=True,          # 检测死连接
    connect_args={"connect_timeout": 2},
)
```

**为什么选 Milvus（不选 pgvector / Pinecone / Qdrant / Weaviate）：**

| 维度 | Milvus | pgvector | Pinecone | Qdrant | Weaviate |
|---|---|---|---|---|---|
| **部署方式** | 自建/Docker/K8s | PostgreSQL 扩展 | 全托管 SaaS | 自建/云 | 自建/云 |
| **成本** | 低（开源免费） | 低（用现有 PG） | 高（按量计费） | 低（开源） | 中（开源+企业版） |
| **数据规模** | 十亿级 | 百万级（PG 限制） | 十亿级 | 十亿级 | 亿级 |
| **混合搜索** | 支持（dense + sparse） | 支持（但弱） | 支持 | 支持 | 支持 |
| **元数据过滤** | 强（表达式引擎） | 中等 | 强 | 强 | 强 |
| **与 LangChain 集成** | 官方支持 | 社区支持 | 官方支持 | 官方支持 | 官方支持 |
| **国内访问** | 自建无问题 | 自建无问题 | 需代理 | 需代理 | 需代理 |

**设计思路：** 这个项目需要本地开发（Docker 一键启动）、十亿级扩展能力、强元数据过滤（ACL 权限），Milvus 是最均衡的选择。pgvector 适合小型项目（数据量 < 100 万），Pinecone 适合不想运维的团队（但贵），Qdrant/Weaviate 也很好但国内网络不稳定。

**官方文档**：
- Pydantic: https://docs.pydantic.dev/latest/
- SQLAlchemy: https://docs.sqlalchemy.org/en/20/
- pymilvus: https://milvus.io/docs/

### 2.4 安全与认证层

| 库 | 版本 | 官方定位 | 在这个项目里干什么 |
|---|---|---|---|
| **python-jose** | 3.5.0 | JOSE（JavaScript Object Signing and Encryption）的 Python 实现 | JWT 生成与验证 |
| **passlib** | 1.7.4 | 密码哈希库 | `pbkdf2_sha256` 哈希密码 |

**JWT 工作流程：**

```
用户登录
  ↓ 验证用户名密码
后端生成 access_token（有效期2小时）+ refresh_token（有效期7天）
  ↓
前端存储 token，后续请求带在 Authorization: Bearer <token> Header 里
  ↓
后端解析 JWT → 取出 user_id、role、department → 判断权限
```

**安装命令：**

```bash
pip install python-jose==3.5.0 passlib==1.7.4
```

**官方文档**：
- python-jose: https://python-jose.readthedocs.io/
- passlib: https://passlib.readthedocs.io/

### 2.5 测试层

| 库 | 版本 | 官方定位 |
|---|---|---|
| **pytest** | 9.0.3 | Python 测试框架 |

**官方文档**：https://docs.pytest.org/

---

## 三、Python 语法特性清单

这个项目用了不少 Python 进阶语法，如果你从 Java/JS 转过来，可能不熟悉。下面是逐个讲解。每个语法点都附带：项目中的真实代码、逐行拆解、类比 Java/JS、官方说法、问答题。

---

> 正在逐个添加中...


---

### 3.1 `async` / `await` 异步函数

**项目中的代码：**

```python
# backend/app/nodes/web_search_node.py
async def web_search_node(state: dict) -> dict:
    query = str(state["query"]).strip()
    search_query = await _augment_weather_query(query, state.get("client_ip"))
    result = await get_web_search_service().search(effective_query)
    return {"structured_data": result}
```

**是什么：** `async def` 定义异步函数，函数内部用 `await` 挂起等待 IO 操作（网络请求、数据库查询、文件读写）。挂起期间，事件循环（event loop）可以去执行其他协程，不会阻塞线程。

**类比：**
- Java：`CompletableFuture.supplyAsync()` 或 Java 21 的 `virtual threads`。
- JavaScript：`async function` + `await`，几乎一模一样。

**为什么用：** LLM 调用（等 OpenAI/Anthropic 回包）、数据库查询、网络搜索都是 IO 密集型的。同步代码要等上一个请求回来才能发下一个；异步代码可以一个线程同时处理成百上千个请求。

**同步 vs 异步对比：**

```python
# 同步写法：3 个 LLM 调用串行，总耗时 = 3 × 2 秒 = 6 秒
result1 = llm.invoke("问题1")   # 阻塞 2 秒，线程啥也干不了
result2 = llm.invoke("问题2")   # 阻塞 2 秒
result3 = llm.invoke("问题3")   # 阻塞 2 秒

# 异步写法：3 个调用同时发出去，总耗时 ≈ 2 秒
result1 = await llm.ainvoke("问题1")   # 挂起，线程去处理其他请求
result2 = await llm.ainvoke("问题2")   # 挂起
result3 = await llm.ainvoke("问题3")   # 挂起
```

**⚠️ 注意：** 上面第二段代码虽然用了 `await`，但仍然是**串行**的（一个完了才下一个）。真正的并行要用 `asyncio.gather`，见 3.2 节。

**官方说法：** "The async def syntax is used to define a native coroutine. The await keyword is used to pass control back to the event loop." —— https://docs.python.org/zh-cn/3/library/asyncio-task.html

**🌟 问答题：**
1. `async def` 定义的函数调用时，前面必须加什么关键字？（答案：`await`，只能在另一个 `async def` 函数里调用）
2. `await` 挂起时，线程是去睡觉了吗？（答案：不是，线程去执行其他协程了）
3. 这个项目里为什么要用 `async`？（答案：LLM 调用、网络搜索都是 IO 密集型，异步可以让一个线程同时处理多个请求）
4. `await` 后面可以跟同步函数吗？（答案：不可以，只能跟 `async def` 定义的协程、或返回 `Awaitable` 的对象）
5. 异步函数不写 `return`，返回什么？（答案：`None`，和同步函数一样）

---

### 3.2 `asyncio.gather` 并行调用

**项目中的代码：**

```python
# backend/app/services/retrieval_pipeline.py（示意）
import asyncio

dense_results, sparse_results = await asyncio.gather(
    dense_retriever.search(query),    # 向量检索（约 100ms）
    sparse_retriever.search(query),   # BM25 检索（约 50ms）
)
```

**是什么：** `asyncio.gather(*aws)` 同时启动多个协程，等**全部**完成后返回结果列表。总耗时 = 最慢的那个协程的耗时，而不是加起来。

**串行 vs 并行对比：**

```python
# 串行：总耗时 = 100ms + 50ms = 150ms
dense = await dense_retriever.search(query)
sparse = await sparse_retriever.search(query)

# 并行：总耗时 = max(100ms, 50ms) = 100ms
dense, sparse = await asyncio.gather(
    dense_retriever.search(query),
    sparse_retriever.search(query),
)
```

**类比：**
- Java：`CompletableFuture.allOf(future1, future2).join()`
- JavaScript：`Promise.all([promise1, promise2])`

**异常处理：** `gather` 默认是"一失败全失败"（`return_exceptions=False`）。如果其中一个协程抛异常，整个 `gather` 立刻抛异常。可以设 `return_exceptions=True` 让它把异常当成结果返回，不中断其他协程。

```python
results = await asyncio.gather(
    task1(),
    task2(),
    return_exceptions=True,  # task2 抛异常也不会影响 task1
)
```

**官方说法：** "Run awaitable objects in the aws sequence concurrently. If any awaitable in aws is a coroutine, it is automatically scheduled as a Task." —— https://docs.python.org/zh-cn/3/library/asyncio-task.html#asyncio.gather

**🌟 问答题：**
1. `asyncio.gather` 和串行写多个 `await` 有什么区别？（答案：`gather` 是并行启动，总耗时等于最慢的；串行是逐个执行，总耗时相加）
2. `gather` 里有一个协程抛异常，默认会怎样？（答案：整个 `gather` 立刻抛异常，其他未完成的协程被取消）
3. 怎么让 `gather` 不"一失败全失败"？（答案：设 `return_exceptions=True`）
4. 这个项目里哪里可以用 `gather` 优化？（答案：dense 检索和 sparse 检索可以并行执行）
5. `gather` 返回的结果顺序和传入顺序一致吗？（答案：一致，第 1 个参数的结果在第 1 个位置）

---

### 3.3 类型注解：`: int`、`-> dict`

**项目中的代码：**

```python
# backend/app/core/config.py
def get_settings() -> Settings:
    ...

# backend/app/nodes/intent_router_node.py
async def intent_router_node(state: dict) -> dict:
    ...
```

**是什么：** 给变量、参数、返回值加类型标记。Python 是动态类型语言，这些注解**不会**在运行时检查，是给 IDE（VSCode/PyCharm）和类型检查工具（如 `mypy`）看的。

**逐行拆解：**

```python
def get_settings() -> Settings:
#   ^^^^^^^^^^^^   ^^^^^^^^^^^^
#   函数名          返回值类型：这个函数执行完后，返回一个 Settings 对象

async def intent_router_node(state: dict) -> dict:
#                             ^^^^^^^^^^      ^^^^
#                             参数名: 类型     返回值类型
```

**类比：**
- Java：`Settings getSettings()` —— 方法签名里的返回值类型。
- TypeScript：`function getSettings(): Settings` —— 几乎一样。

**⚠️ 重要：** Python 的类型注解在运行时**不会报错**。`def f(x: int)` 你传字符串进去也能跑。但 Pydantic 会在运行时**真正检查**（因为 Pydantic 用反射读取注解并强制校验）。

**官方说法：** "Type hints are a syntax for indicating the type of a value within your Python code. They are not enforced by the Python runtime, but can be used by third-party tools such as type checkers, IDEs, linters, etc." —— https://docs.python.org/zh-cn/3/library/typing.html

**🌟 问答题：**
1. `def f(x: int) -> str:` 中，`x` 可以传字符串吗？运行时会报错吗？（答案：可以传，Python 运行时不会报错；但 mypy 或 Pydantic 会检查出来）
2. `-> dict` 在 Java 里对应什么？（答案：方法签名最后的返回类型，如 `Map<String, Object> methodName()`）
3. 类型注解是给谁看的？（答案：IDE、类型检查工具如 mypy、Pydantic 运行时校验）
4. 这个项目为什么几乎所有函数都有类型注解？（答案：Pydantic 项目的基础风格，配合 IDE 自动补全和类型检查）
5. `async def` 前面可以不加类型注解吗？（答案：可以，注解是可选的，但项目规范要求加）

---

### 3.4 联合类型：`str | None`、`list[str]`

**项目中的代码：**

```python
# backend/app/core/llm.py
def get_chat_model(*, temperature: float = 0.1, tags: Sequence[str] | None = None) -> BaseChatModel | None:

# backend/app/nodes/web_search_node.py
async def _augment_weather_query(query: str, client_ip: str | None) -> str | None:
```

**是什么：** `|` 表示"或者"，`str | None` 意思是"字符串或者 None"。`list[str]` 意思是"字符串列表"。

**符号拆解表：**

| 符号 | 读法 | 含义 | 类比 Java |
|------|------|------|-----------|
| `str \| None` | str 或 None | 可以是字符串，也可以是空值 | `Optional<String>` |
| `list[str]` | 字符串列表 | 列表里每个元素都是字符串 | `List<String>` |
| `dict[str, Any]` | 字符串键任意值字典 | 键是字符串，值不限 | `Map<String, Object>` |
| `tuple[int, str]` | 整数和字符串的元组 | 固定长度，第 1 个是 int，第 2 个是 str | 没有直接对应，接近 `Pair<Integer, String>` |

**为什么用 `|` 而不是 `Optional`：** Python 3.10+ 引入了 `X | Y` 语法，比 `Optional[X]` 更简洁直观。这个项目用 Python 3.11+，所以可以用新语法。

```python
# 老写法（Python 3.9 及之前）
from typing import Optional, List
 def f(x: Optional[str]) -> List[int]:
     ...

# 新写法（Python 3.10+）
def f(x: str | None) -> list[int]:
    ...
```

**官方说法：** "The union type operator | was introduced in Python 3.10. It enables cleaner type hint syntax." —— https://docs.python.org/zh-cn/3/library/typing.html#typing.Union

**🌟 问答题：**
1. `str | None` 在 Java 里对应什么类型？（答案：`Optional<String>`）
2. `list[str]` 在旧版 Python 里怎么写？（答案：`from typing import List; List[str]`）
3. `dict[str, Any]` 中 `Any` 是什么意思？（答案：可以是任何类型）
4. 为什么这个项目用 `str | None` 而不是 `Optional[str]`？（答案：Python 3.10+ 新语法更简洁，项目用 Python 3.11+）
5. `BaseChatModel | None` 作为返回值，调用方应该怎么处理？（答案：需要判断返回值是否为 None，如 `if model is not None:`）

---

### 3.5 `from __future__ import annotations`

**项目中的代码：**

```python
# backend/app/core/config.py
from __future__ import annotations

class Settings:
    def copy(self) -> Settings:   # 类内部引用自己，不报错
        return Settings()
```

**是什么：** 让类型注解变成**字符串形式的延迟解析**。没有这个导入，类内部引用自己会报 `NameError: name 'Settings' is not defined`。

**为什么需要：** Python 是逐行解释执行的。执行到 `-> Settings` 时，`class Settings:` 还没定义完，所以找不到 `Settings` 这个名字。`__future__` 把注解存成字符串，等整个类定义完再解析。

**类比：**
- Java：编译器能先扫一遍所有类定义，再开始编译方法体，所以不会出现"向前引用"问题。
- TypeScript：类型在编译时擦除，运行时不存在，所以没有这个问题。

**所有 `__future__` 导入的作用：**

| 导入 | 作用 | 在哪个版本成为默认 |
|------|------|------------------|
| `annotations` | 延迟解析类型注解 | Python 3.14（计划中） |
| `print_function` | 把 `print` 变成函数 | Python 3.0 |
| `division` | `/` 做真除法，`//` 做整除 | Python 3.0 |

**官方说法：** "The annotations future statement instructs the Python interpreter to treat all annotations as strings. This enables forward references." —— https://docs.python.org/zh-cn/3/library/__future__.html

**🌟 问答题：**
1. 为什么类内部 `def copy(self) -> Settings:` 需要 `from __future__ import annotations`？（答案：Python 逐行执行，到 `-> Settings` 时类还没定义完，会报 NameError）
2. 这个导入让注解变成什么形式？（答案：字符串形式的延迟解析，等类定义完再解析）
3. Java 为什么没有这个问题？（答案：Java 编译器先扫一遍所有类定义，再编译方法体）
4. `from __future__` 是什么意思？（答案：启用未来版本的特性，让当前代码兼容未来语法）
5. 如果不用 `__future__`，怎么解决向前引用？（答案：用字符串 `'Settings'` 代替 `Settings`，或从 `typing` 导入 `Self`）

---

### 3.6 `@lru_cache` 缓存装饰器

**项目中的代码：**

```python
# backend/app/core/config.py
from functools import lru_cache

@lru_cache
def get_settings() -> Settings:
    if os.getenv("TONGTONG_TESTING") == "1":
        settings = Settings(_env_file=None)
    else:
        settings = Settings()
    settings.ensure_directories()
    settings.apply_runtime_env()
    return settings
```

**是什么：** `@lru_cache` 是 "Least Recently Used Cache" 的缩写。它记住函数的输入参数和返回值，下次用同样参数调用时，直接返回缓存，不执行函数体。

**逐行拆解：**

```python
@lru_cache                      # 装饰器：给 get_settings 加缓存能力
                                # 第一次调用：执行函数体，创建对象，记住结果
                                # 第二次及以后：直接返回记住的结果，0 开销
def get_settings() -> Settings: # 定义函数
    ...
    return settings              # 返回配置对象

# 调用时：
s1 = get_settings()  # 第一次：执行函数体，耗时约 10ms
s2 = get_settings()  # 第二次：直接返回缓存，耗时约 0.001ms
assert s1 is s2      # is 比较的是内存地址，True 表示是同一个对象
```

**类比：**
- Java：`@Cacheable`（Spring）或 Guava 的 `CacheLoader`。
- JavaScript：手动用 `Map` 做 memoization。

**这个项目里用了 `@lru_cache` 的函数：**
- `get_settings()`：避免重复解析 `.env` 文件。
- `get_chat_model()`：避免重复创建 LLM 客户端。
- `get_office_assistant_graph()`：避免重复编译 LangGraph。

**缓存大小限制：** 默认 `maxsize=128`，缓存最近 128 个不同的参数组合。对于无参数函数（如 `get_settings()`），永远只缓存 1 个结果。

**官方说法：** "Decorator to wrap a function with a memoizing callable that saves up to the maxsize most recent calls." —— https://docs.python.org/zh-cn/3/library/functools.html#functools.lru_cache

**🌟 问答题：**
1. `@lru_cache` 的作用是什么？（答案：缓存函数结果，相同参数直接返回缓存，避免重复执行）
2. `assert s1 is s2` 为 True 说明什么？（答案：两个变量指向内存中的同一个对象）
3. 这个项目里哪些函数用了 `@lru_cache`？（答案：get_settings、get_chat_model、get_office_assistant_graph）
4. `@lru_cache` 默认缓存多少个不同的参数组合？（答案：128 个）
5. 如果函数参数是可变对象（如 `list`），`@lru_cache` 能工作吗？（答案：不能，因为 list 不能作为字典的键，会报 TypeError）

---

### 3.7 `@classmethod`、`@staticmethod`、`@property`

**项目中的代码：**

```python
# backend/app/core/config.py
class Settings(BaseSettings):
    @classmethod
    def settings_customise_sources(cls, ...):
        # cls 是类本身，不是实例
        return (init_settings, dotenv_settings, env_settings)
```

**是什么：**
- `@classmethod`：类方法，第一个参数是类本身 `cls`，不是实例 `self`。
- `@staticmethod`：静态方法，不需要 `self` 或 `cls`，和普通函数一样，只是挂在类名下。
- `@property`：把方法变成属性访问，调用时不用加括号。

**三者对比：**

| 装饰器 | 第一个参数 | 调用方式 | 类比 Java |
|--------|-----------|----------|-----------|
| 普通方法 | `self`（实例） | `obj.method()` | 实例方法 |
| `@classmethod` | `cls`（类） | `Class.method()` 或 `obj.method()` | `static` 方法（但第一个参数是 Class） |
| `@staticmethod` | 无 | `Class.method()` 或 `obj.method()` | `static` 方法 |
| `@property` | `self` | `obj.attr`（不加括号） | getter 方法 |

**`@property` 示例：**

```python
class Circle:
    def __init__(self, radius):
        self.radius = radius

    @property
    def area(self):
        return 3.14 * self.radius ** 2

c = Circle(5)
print(c.area)   # 不用括号，像访问属性一样。输出 78.5
```

**官方说法：**
- classmethod: "Transform a method into a class method. A class method receives the class as implicit first argument." —— https://docs.python.org/zh-cn/3/library/functions.html#classmethod
- staticmethod: "Transform a method into a static method. A static method does not receive an implicit first argument." —— https://docs.python.org/zh-cn/3/library/functions.html#staticmethod
- property: "Return a property attribute." —— https://docs.python.org/zh-cn/3/library/functions.html#property

**🌟 问答题：**
1. `@classmethod` 的第一个参数叫什么？代表什么？（答案：`cls`，代表类本身，不是实例）
2. `@staticmethod` 和 `@classmethod` 的核心区别是什么？（答案：staticmethod 没有隐式第一个参数，classmethod 有 `cls`）
3. `@property` 的作用是什么？（答案：把方法变成属性，调用时不用加括号）
4. Java 里的 `static` 方法更接近 Python 的 `@classmethod` 还是 `@staticmethod`？（答案：`@staticmethod`，因为 Java static 方法不能访问类的非静态成员）
5. `settings_customise_sources` 为什么用 `@classmethod` 而不是 `@staticmethod`？（答案：因为方法内部需要访问 `cls` 来调用类级别的配置）

---

### 3.8 `@asynccontextmanager` / `with` 上下文管理器

**项目中的代码：**

```python
# backend/app/core/database.py
@contextmanager
def get_sqlite_connection():
    connection = sqlite3.connect(get_settings().business_db_path)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
    finally:
        connection.close()

# 使用：
with get_sqlite_connection() as conn:
    cursor = conn.execute("SELECT * FROM employees")
```

**是什么：** `with` 语句自动管理资源的生命周期——进入时初始化，退出时清理。不管中间是否抛异常，`finally` 里的清理代码一定会执行。

**逐行拆解：**

```python
@contextmanager           # 把这个函数变成上下文管理器
def get_sqlite_connection():
    connection = ...       # (1) 进入 with 块时执行：创建连接
    try:
        yield connection   # (2) yield：把连接交给 with 块里的代码使用
    finally:
        connection.close() # (3) 退出 with 块时执行：关闭连接，无论是否抛异常
```

**类比：**
- Java：`try-with-resources`（`try (Connection conn = ...) { ... }`）
- JavaScript：`using` 提案（TC39 Stage 3）

**异步版本 `@asynccontextmanager`：**

```python
# backend/app/core/lifespan.py
@asynccontextmanager
async def app_lifespan(app: FastAPI):
    # 启动时执行
    ensure_business_database()
    get_knowledge_service().rebuild_index()
    yield  # 应用开始接收请求
    # 关闭时执行
    logger.info("应用关闭...")
```

**官方说法：** "Context managers allow you to allocate and release resources precisely when you want to. The most widely used example of context managers is the with statement." —— https://docs.python.org/zh-cn/3/reference/datamodel.html#context-managers

**🌟 问答题：**
1. `with` 语句的作用是什么？（答案：自动管理资源生命周期，确保退出时清理）
2. `yield` 在 `@contextmanager` 里是什么意思？（答案：把资源交给 with 块使用，with 块结束后继续执行 yield 后面的代码）
3. `finally` 块什么时候执行？（答案：无论 try 块是否抛异常，finally 都会执行）
4. `@asynccontextmanager` 和 `@contextmanager` 的区别？（答案：前者用于异步代码，函数里可以用 `await`）
5. Java 的 `try-with-resources` 和 Python 的 `with` 有什么区别？（答案：Java 要求资源实现 `AutoCloseable`，Python 更灵活，用 `@contextmanager` 装饰器即可）

---

### 3.9 `yield` 同步生成器

**是什么：** `yield` 让函数变成"生成器"——每次 `yield` 一个值后暂停，下次从暂停处继续。不像 `return` 那样一次返回全部然后结束。

**同步生成器示例：**

```python
def read_large_file(path):
    with open(path, 'r') as f:
        for line in f:
            yield line.strip()  # 每次 yield 一行，不一次性读入内存

# 使用：
for line in read_large_file('big.txt'):
    print(line)  # 内存里只有一行
```

**yield vs return 对比：**

| 特性 | return | yield |
|------|--------|-------|
| 调用次数 | 一次 | 多次 |
| 函数状态 | 执行完销毁 | 暂停保留，下次继续 |
| 返回值 | 一个对象 | 一个可迭代序列 |
| 内存占用 | 一次性返回全部 | 流式产出，省内存 |

**类比：**
- Java：`Stream.iterator()` 或 `Iterable<T>` 接口。
- JavaScript：生成器函数 `function*() { yield ... }`。

**官方说法：** "Generators are a simple and powerful tool for creating iterators. They are written like regular functions but use the yield statement whenever they want to return data." —— https://docs.python.org/zh-cn/3/tutorial/classes.html#generators

**🌟 问答题：**
1. `yield` 和 `return` 的核心区别？（答案：yield 暂停保留状态，可以多次产出；return 结束函数，一次返回）
2. 生成器的内存优势是什么？（答案：流式产出，不需要一次性把所有结果放在内存里）
3. 怎么判断一个函数是生成器？（答案：函数体里用了 `yield`）
4. 生成器可以用 `for` 循环遍历吗？（答案：可以，生成器是可迭代对象）
5. 生成器遍历完一次后，还能再遍历吗？（答案：不能，生成器是一次性的，需要重新调用函数创建新的生成器）

---

### 3.10 `async for` / 异步生成器

**项目中的代码：**

```python
# backend/app/core/streaming.py
async def iter_sse(self):
    while True:
        event = await self._queue.get()
        if event is None:
            break
        body = {"type": event.type, "data": event.data}
        yield f"data: {json.dumps(body, ensure_ascii=False)}\n\n"
```

**是什么：** 异步生成器 = 生成器 + 异步。`async def` 里用了 `yield`，调用方用 `async for` 遍历。每次 `await` 挂起等待新数据，不阻塞事件循环。

**逐行拆解：**

```python
async def iter_sse(self):           # async：异步函数
    while True:                     # 无限循环
        event = await self._queue.get()  # await：挂起等待队列有新数据
        if event is None:           # None 是哨兵值，表示"结束"
            break
        yield f"data: ...\n\n"      # yield：产出一段 SSE 数据，暂停
```

**调用方：**

```python
async for chunk in streamer.iter_sse():
    # 每次收到一个 chunk，立即发给客户端
    await websocket.send(chunk)
```

**类比：**
- Java：`AsyncIterator<T>` 或 Kotlin 的 `Flow`。
- JavaScript：`async function*() { yield ... }` + `for await (const x of gen())`。

**为什么 SSE 必须用异步生成器：**
- 如果用同步生成器，`yield` 时不能 `await`，无法挂起等待队列数据。
- 异步生成器可以在 `yield` 之间 `await`，完美配合 `asyncio.Queue`。

**官方说法：** "An asynchronous generator function is a coroutine that returns an asynchronous generator iterator. It is defined using async def and uses yield to produce values." —— https://docs.python.org/zh-cn/3/reference/expressions.html#asynchronous-generator-functions

**🌟 问答题：**
1. 异步生成器和同步生成器的区别？（答案：异步生成器里可以用 `await`，调用方用 `async for`）
2. `event is None` 为什么要 `break`？（答案：None 是哨兵值，表示数据发送完毕）
3. 调用异步生成器用什么语句？（答案：`async for x in gen():`）
4. 为什么 `iter_sse()` 必须写成异步生成器，不能写成普通生成器？（答案：因为里面要 `await self._queue.get()`，普通生成器不能 await）
5. `yield` 在异步生成器里会阻塞事件循环吗？（答案：不会，yield 只是暂停当前协程，事件循环可以去执行其他协程）

---

### 3.11 `lambda` 匿名函数

**项目中的代码：**

```python
# backend/app/core/logging.py
redacted = PHONE_PATTERN.sub(
    lambda match: f"{match.group(0)[:3]}****{match.group(0)[-4:]}",
    message
)

# backend/app/services/history_service.py
sessions.sort(key=lambda item: item["updated_at"], reverse=True)

# backend/app/chains/intent_chain.py
intent, hit_words, fallbacks = max(matches, key=lambda item: len(item[1]))
```

**是什么：** `lambda` 创建匿名函数——没有名字、只能写一行表达式、不能写语句（如 `if` 块、`for` 循环）。适合作为简单回调传给其他函数。

**lambda 语法：**

```python
lambda 参数: 表达式

# 等价于：
def 匿名函数(参数):
    return 表达式
```

**项目中三种典型用法：**

| 用法 | 代码 | 作用 |
|------|------|------|
| `sorted()` / `max()` 的 `key` | `max(matches, key=lambda item: len(item[1]))` | 告诉 `max` 按什么标准比较 |
| `sort()` 的 `key` | `sessions.sort(key=lambda item: item["updated_at"])` | 告诉 `sort` 按哪个字段排序 |
| 正则替换的回调 | `re.sub(lambda match: ...)` | 每次匹配到时，调用 lambda 生成替换文本 |

**类比：**
- Java：`Comparator.comparing(item -> item.getUpdatedAt())` 或 lambda 表达式 `(a, b) -> ...`。
- JavaScript：箭头函数 `item => item.updated_at`。

**⚠️ 注意：** lambda 只能写一行表达式。如果逻辑复杂，应该用 `def` 定义普通函数。

**官方说法：** "Lambda expressions (sometimes called lambda forms) are used to create anonymous functions. The expression lambda parameters: expression yields a function object." —— https://docs.python.org/zh-cn/3/reference/expressions.html#lambda

**🌟 问答题：**
1. `lambda` 和 `def` 的核心区别？（答案：lambda 是匿名、只能写一行表达式；def 有名字、可以多行、可以写语句）
2. `sessions.sort(key=lambda item: item["updated_at"])` 是什么意思？（答案：按每个元素的 `updated_at` 字段排序）
3. `max(matches, key=lambda item: len(item[1]))` 返回什么？（答案：返回 `matches` 中第 2 个元素长度最大的那个项）
4. lambda 里能写 `for` 循环吗？（答案：不能，lambda 只能包含一个表达式）
5. 这个项目里 `lambda` 主要用在哪些场景？（答案：`sort`/`max` 的 `key` 参数、正则替换的回调函数）

---

### 3.12 `try` / `except` / `finally` / `raise`

**项目中的代码：**

```python
# backend/app/core/security.py
try:
    payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
except jwt.ExpiredSignatureError as exc:
    raise ValueError("访问令牌已过期") from exc
except jwt.JWTError as exc:
    raise ValueError("访问令牌无效") from exc
```

**是什么：** 异常处理机制。`try` 块里放可能出错的代码；`except` 捕获特定异常并处理；`finally` 里的代码无论是否出错都会执行；`raise` 主动抛异常。

**异常链 `raise ... from ...`：**

```python
try:
    payload = jwt.decode(...)
except jwt.ExpiredSignatureError as exc:
    raise ValueError("访问令牌已过期") from exc
    # 效果：保留原始异常信息，同时抛出一个更友好的新异常
```

**不加 `from` vs 加 `from`：**

```python
# 不加 from：原始异常信息丢失
except Exception as exc:
    raise ValueError("出错了")        # 只看到 ValueError，不知道原始是什么

# 加 from：保留异常链
except Exception as exc:
    raise ValueError("出错了") from exc  # 看到 ValueError，也能追溯到原始异常
```

**类比：**
- Java：`try { ... } catch (Exception e) { throw new RuntimeException("msg", e); } finally { ... }`
- JavaScript：`try { ... } catch (e) { throw new Error("msg", { cause: e }); } finally { ... }`

**项目中常见的异常处理模式：**

```python
# 模式 1：内部捕获，返回降级结果
try:
    result = await search_service.search(query)
except Exception:
    return {"web_search_failed": True, "message": "搜索不可用"}

# 模式 2：转换异常类型，抛给上层
try:
    payload = jwt.decode(token, ...)
except jwt.JWTError as exc:
    raise ValueError("令牌无效") from exc

# 模式 3：finally 确保资源释放
try:
    connection = create_connection()
    result = connection.query(sql)
finally:
    connection.close()  # 无论成功失败都关闭
```

**官方说法：** "The try statement specifies exception handlers and/or cleanup code for a group of statements. The raise statement allows the programmer to force a specified exception to occur." —— https://docs.python.org/zh-cn/3/tutorial/errors.html

**🌟 问答题：**
1. `except jwt.ExpiredSignatureError as exc` 中 `exc` 是什么？（答案：捕获到的异常对象）
2. `raise ValueError("...") from exc` 和直接 `raise ValueError("...")` 有什么区别？（答案：`from` 保留异常链，可以追溯原始异常；不加 `from` 原始异常信息丢失）
3. `finally` 块什么时候执行？（答案：无论 try 块是否抛异常，finally 都会执行）
4. 如果一个函数内部 `try...except` 捕获了异常但没 `raise`，调用方会知道这个函数出错了吗？（答案：不会，异常被吞掉了，调用方看到的是正常返回值）
5. 这个项目里 `web_search_node` 用了哪种异常处理模式？（答案：模式 1——内部捕获，返回降级结果，不让异常往上抛）

---

### 3.13 `*` 强制关键字参数 / `**` 解包字典

**项目中的代码：**

```python
# backend/app/core/llm.py
def get_chat_model(*, temperature: float = 0.1, streaming: bool = False):
    ...

# 调用时必须写参数名
g get_chat_model(temperature=0.5)       # ✅ 正确
# get_chat_model(0.5)                   # ❌ 报错！不能按位置传

# backend/app/core/llm.py
client_kwargs = {"api_key": settings.openai_api_key}
return ChatOpenAI(**client_kwargs, model=settings.openai_model)
# 等价于：ChatOpenAI(api_key=settings.openai_api_key, model=settings.openai_model)
```

**`*` 强制关键字参数：** `*` 后面的参数必须用名字传，不能按位置传。防止参数顺序搞错。

```python
def f(a, b, *, c, d):  # a, b 可以按位置传；c, d 必须写名字
    pass

f(1, 2, c=3, d=4)   # ✅
f(1, 2, 3, 4)        # ❌ TypeError: f() takes 2 positional arguments but 4 were given
```

**`**` 解包字典：** 把字典展开成关键字参数。

```python
kwargs = {"temperature": 0.5, "streaming": True}
get_chat_model(**kwargs)
# 等价于：get_chat_model(temperature=0.5, streaming=True)
```

**`*args` 和 `**kwargs`（虽然这个项目里没直接用，但属于同一知识点）：**

```python
def f(*args, **kwargs):
    # *args 接收多余的位置参数，变成元组
    # **kwargs 接收多余的关键字参数，变成字典
    pass

f(1, 2, 3, a=4, b=5)
# args = (1, 2, 3)
# kwargs = {"a": 4, "b": 5}
```

**类比：**
- Java：`...` 可变参数（`void f(String... args)`），但没有 `**kwargs` 对应物。
- JavaScript：`...args` 展开运算符 + `func({...obj})` 解构赋值。

**官方说法：**
- "Keyword-only parameters are parameters that can only be supplied by keyword. They are defined after a single `*` in the function definition." —— https://docs.python.org/zh-cn/3/tutorial/controlflow.html#keyword-arguments
- "The `**` operator is used to unpack a dictionary into keyword arguments." —— https://docs.python.org/zh-cn/3/tutorial/controlflow.html#unpacking-argument-lists

**🌟 问答题：**
1. `def f(*, a, b):` 中 `*` 的作用是什么？（答案：`*` 后面的参数必须用关键字传，不能按位置传）
2. `get_chat_model(0.5)` 为什么会报错？（答案：因为参数定义是 `*, temperature=...`，必须写 `temperature=0.5`）
3. `**kwargs` 把字典展开成什么？（答案：展开成关键字参数）
4. `dict(**{"a": 1}, b=2)` 的结果是什么？（答案：`{"a": 1, "b": 2}`）
5. Java 的 `void f(String... args)` 对应 Python 的什么？（答案：`*args`，接收可变数量的位置参数）

---

### 3.14 列表推导式 / 字典推导式 / 生成器表达式

**项目中的代码：**

```python
# backend/app/nodes/generate_node.py
source_lines = "\n".join(
    f"{item['source_file']} 第{item['page_num']}段：{item['snippet']}"
    for item in state["sources"]
)

# backend/app/services/business_db_service.py
return [dict(row) for row in rows]

# backend/app/chains/intent_chain.py
hit_words = [word for word in keywords if word.lower() in query.lower()]
```

**是什么：** 用一行代码创建列表/字典/生成器，比 `for` 循环更简洁。

**三种推导式对比：**

```python
# 列表推导式 [表达式 for 变量 in 可迭代对象 if 条件]
result = [x * 2 for x in range(5)]           # [0, 2, 4, 6, 8]
result = [x for x in range(10) if x % 2 == 0]  # [0, 2, 4, 6, 8]

# 字典推导式 {键表达式: 值表达式 for ...}
result = {x: x**2 for x in range(5)}         # {0: 0, 1: 1, 2: 4, 3: 9, 4: 16}

# 生成器表达式 (表达式 for 变量 in ...)
result = (x * 2 for x in range(1000000))     # 不占用内存，按需生成
```

**推导式 vs for 循环：**

```python
# for 循环写法（4 行）
hit_words = []
for word in keywords:
    if word.lower() in query.lower():
        hit_words.append(word)

# 列表推导式写法（1 行）
hit_words = [word for word in keywords if word.lower() in query.lower()]
```

**类比：**
- Java：`list.stream().map(x -> x * 2).filter(x -> x > 0).collect(Collectors.toList())`
- JavaScript：`array.map(x => x * 2).filter(x => x > 0)`

**⚠️ 注意：** 推导式适合简单逻辑。如果逻辑复杂（多层嵌套、多个条件），用普通 `for` 循环可读性更好。

**官方说法：** "List comprehensions provide a concise way to create lists. Common applications are to make new lists where each element is the result of some operations applied to each member of another sequence." —— https://docs.python.org/zh-cn/3/tutorial/datastructures.html#list-comprehensions

**🌟 问答题：**
1. `[x for x in range(10) if x % 2 == 0]` 的结果是什么？（答案：`[0, 2, 4, 6, 8]`）
2. 列表推导式和生成器表达式的区别？（答案：列表推导式一次性生成全部结果存在内存；生成器表达式按需生成，省内存）
3. `[dict(row) for row in rows]` 是什么意思？（答案：把 rows 里每一行转成字典，组成一个列表）
4. 字典推导式的语法是什么？（答案：`{键: 值 for 变量 in 可迭代对象}`）
5. 推导式里可以嵌套 `for` 吗？（答案：可以，但不推荐，可读性差）

---

### 3.15 `f-string` 格式化 / 三元表达式

**项目中的代码：**

```python
# backend/app/nodes/generate_node.py
prefix = f"你最近一期（{month}）的薪酬信息：" if month else "你最近一期的薪酬信息："

# backend/app/nodes/web_search_node.py
body = "，".join(details) if details else "天气信息待确认"

# backend/app/nodes/web_search_node.py
temp_text = f"最低气温 {report.temp_low_c}°C"
```

**`f-string`（格式化字符串字面量）：**

```python
name = "张三"
age = 30

# f-string：在字符串前加 f，大括号里直接写变量或表达式
message = f"姓名：{name}，年龄：{age}，明年{age + 1}岁"
# 结果："姓名：张三，年龄：30，明年31岁"
```

**三种字符串格式化方式对比：**

| 方式 | 示例 | 推荐度 |
|------|------|--------|
| f-string | `f"Hello {name}"` | ⭐⭐⭐ 最推荐，可读性最好 |
| `%` 格式化 | `"Hello %s" % name` | ⭐ 老旧，不推荐 |
| `.format()` | `"Hello {}".format(name)` | ⭐⭐ 较灵活，但比 f-string 啰嗦 |

**三元表达式：**

```python
# 语法：值1 if 条件 else 值2
result = "是" if x > 0 else "否"

# 等价于：
if x > 0:
    result = "是"
else:
    result = "否"
```

**项目中三元表达式的典型用法：**

```python
# 有值就用，没值给默认值
body = "，".join(details) if details else "天气信息待确认"

# 根据条件选不同的字符串
prefix = f"（{month}）" if month else ""
```

**类比：**
- Java：`String.format("Hello %s", name)` 或 `"Hello %s".formatted(name)`（Java 15+）。三元：`condition ? "是" : "否"`。
- JavaScript：模板字符串 `` `Hello ${name}` ``。三元：`condition ? "是" : "否"`。

**官方说法：** "Formatted string literals (also called f-strings for short) let you include the value of Python expressions inside a string by prefixing the string with f or F." —— https://docs.python.org/zh-cn/3/reference/lexical_analysis.html#f-strings

**🌟 问答题：**
1. `f"结果：{x + y}"` 中大括号里可以写什么？（答案：变量、表达式、函数调用，几乎任何 Python 表达式）
2. 三元表达式 `a if cond else b` 中，什么时候返回 `a`，什么时候返回 `b`？（答案：`cond` 为真返回 `a`，否则返回 `b`）
3. `"，".join(details) if details else "默认"` 是什么意思？（答案：如果 details 非空，用逗号连接；否则返回"默认"）
4. f-string 和 `.format()` 哪个更快？（答案：f-string 更快，因为它在编译时解析）
5. Java 的三元表达式 `cond ? a : b` 和 Python 的 `a if cond else b` 顺序一样吗？（答案：不一样！Python 是 `真值 if 条件 else 假值`，Java 是 `条件 ? 真值 : 假值`）

---

### 3.16 `dict.get()` / `enumerate()` / `zip()` / `sorted(key=...)`

**项目中的代码：**

```python
# backend/app/nodes/generate_node.py
order = structured_data.get("travel_order") if structured_data else None

# backend/app/services/weather_extractor.py
candidates.sort(key=lambda x: x[0], reverse=True)

# backend/app/chains/grading_chain.py
for index, item in enumerate(result.results[:5], start=1):
    ...
```

**`dict.get(key, default)`：** 安全地取字典值，key 不存在时返回默认值（不抛异常）。

```python
d = {"a": 1}

# 用 [] 取，key 不存在会抛 KeyError
# x = d["b"]  # ❌ KeyError

# 用 .get() 取，key 不存在返回 None 或默认值
x = d.get("b")        # None
x = d.get("b", 0)     # 0（自定义默认值）
```

**`enumerate(iterable, start=0)`：** 同时获取索引和元素。

```python
items = ["a", "b", "c"]
for index, item in enumerate(items, start=1):
    print(index, item)
# 输出：
# 1 a
# 2 b
# 3 c
```

**`sorted(iterable, key=func)`：** 排序，key 指定排序依据。

```python
items = [{"score": 3}, {"score": 1}, {"score": 2}]
result = sorted(items, key=lambda x: x["score"])
# [{"score": 1}, {"score": 2}, {"score": 3}]
```

**类比：**
- Java：`Map.getOrDefault(key, default)`、`IntStream.range().boxed().zip(list.stream())`、`Collections.sort(list, Comparator.comparing(...))`。
- JavaScript：`obj[key] ?? default`、`Array.prototype.map((item, index) => ...)`、`Array.prototype.sort((a, b) => ...)`。

**官方说法：**
- dict.get: "Return the value for key if key is in the dictionary, else default." —— https://docs.python.org/zh-cn/3/library/stdtypes.html#dict.get
- enumerate: "Return an enumerate object." —— https://docs.python.org/zh-cn/3/library/functions.html#enumerate
- sorted: "Return a new sorted list from the items in iterable." —— https://docs.python.org/zh-cn/3/library/functions.html#sorted

**🌟 问答题：**
1. `d.get("key")` 和 `d["key"]` 的区别？（答案：`.get()` key 不存在返回 None；`[]` key 不存在抛 KeyError）
2. `enumerate(items, start=1)` 中 `start=1` 的作用？（答案：索引从 1 开始，而不是默认的 0）
3. `sorted(items, key=lambda x: x["score"], reverse=True)` 是什么意思？（答案：按 score 字段降序排序）
4. 为什么项目中 `structured_data.get("travel_order")` 比 `structured_data["travel_order"]` 更安全？（答案：structured_data 可能为 None 或不包含该 key，用 get 不抛异常）
5. `zip([1, 2], ["a", "b"])` 的结果是什么？（答案：`[(1, "a"), (2, "b")]`，把两个列表按位置配对）

---

### 3.17 `isinstance()` / `hasattr()` / 切片 / 解包赋值

**项目中的代码：**

```python
# backend/app/nodes/knowledge_rag_node.py
if user is not None and not isinstance(user, CurrentUser):
    user = None

# backend/app/chains/planner_chain.py
content = result.content if hasattr(result, "content") else str(result)

# backend/app/chains/response_chain.py
if isinstance(chunk_content, list):
    ...
elif isinstance(chunk_content, str):
    ...
```

**`isinstance(obj, type)`：** 判断对象是否是指定类型（或其子类）。比 `type(obj) == type` 更好，因为它支持继承。

```python
class Animal: pass
class Dog(Animal): pass

d = Dog()
isinstance(d, Dog)      # True
isinstance(d, Animal)   # True（继承链上的父类也认）
type(d) == Animal       # False（直接比较类型，不考虑继承）
```

**`hasattr(obj, name)`：** 判断对象是否有某个属性。

```python
class Person:
    name = "张三"

p = Person()
hasattr(p, "name")      # True
hasattr(p, "age")       # False
```

**切片（Slicing）：**

```python
items = [0, 1, 2, 3, 4, 5]

items[0:3]      # [0, 1, 2]      从索引 0 到 2（不含 3）
items[:3]       # [0, 1, 2]      从头开始到索引 2
items[3:]       # [3, 4, 5]      从索引 3 到末尾
items[-2:]      # [4, 5]         最后两个
items[::2]      # [0, 2, 4]      每隔一个取一个
items[::-1]     # [5, 4, 3, 2, 1, 0]  反转
```

**解包赋值（Unpacking）：**

```python
# 同时赋值多个变量
a, b = 1, 2

# 交换变量（不用临时变量）
a, b = b, a

# 解压列表
dense, sparse = results  # results 是长度为 2 的列表/元组

# 用 * 收集剩余元素
first, *rest = [1, 2, 3, 4]  # first=1, rest=[2, 3, 4]
```

**类比：**
- Java：`obj instanceof Type`、`obj.getClass().getDeclaredField("name") != null`、数组没有内置切片（要用 `Arrays.copyOfRange`）。
- JavaScript：`typeof obj === "string"`、`"name" in obj`、数组 `.slice(start, end)`、解构赋值 `const [a, b] = arr`。

**官方说法：**
- isinstance: "Return True if the object argument is an instance of the classinfo argument." —— https://docs.python.org/zh-cn/3/library/functions.html#isinstance
- hasattr: "The arguments are an object and a string. The result is True if the string is the name of one of the object's attributes." —— https://docs.python.org/zh-cn/3/library/functions.html#hasattr

**🌟 问答题：**
1. `isinstance(d, Animal)` 和 `type(d) == Animal` 有什么区别？（答案：isinstance 考虑继承链，子类实例也返回 True；type 直接比较类型，不考虑继承）
2. `hasattr(result, "content")` 的作用？（答案：判断 result 对象是否有 content 属性，有就取，没有就转字符串）
3. `items[-2:]` 是什么意思？（答案：取列表最后两个元素）
4. `a, b = b, a` 在 Python 里是怎么工作的？（答案：Python 先计算右边，打包成元组，再解压给左边，所以不需要临时变量）
5. 项目中 `isinstance` 主要用来做什么？（答案：类型检查和安全降级，如检查 state["user"] 是否是 CurrentUser 类型）

---

### 3.18 `__init__.py` 与模块导入系统

**项目中的结构：**

```
backend/app/
├── __init__.py          # 空文件，标记这是一个 Python 包
├── main.py              # 可以直接运行
├── core/
│   ├── __init__.py      # 可能导出了一些公共接口
│   ├── config.py        # 定义 get_settings()
│   └── ...
└── nodes/
    ├── __init__.py      # 空文件
    ├── intent_router_node.py
    └── ...
```

**是什么：** `__init__.py` 是一个特殊文件，告诉 Python"这个目录是一个包（package），可以导入"。没有这个文件，Python 不会把目录当成模块来导入（Python 3.3+ 有隐式命名空间包，但显式 `__init__.py` 仍是最佳实践）。

**导入方式：**

```python
# 绝对导入（项目中最常用）
from app.core.config import get_settings
from app.nodes.intent_router_node import intent_router_node

# 相对导入（同包内使用）
from .config import get_settings      # 当前包的 config 模块
from ..models.auth import CurrentUser  # 父包的 models.auth 模块
```

**`__init__.py` 的作用不只是标记包：**

```python
# backend/app/core/__init__.py
from .config import get_settings
from .llm import get_chat_model

# 这样外部可以简写：
from app.core import get_settings   # 不用写 from app.core.config import ...
```

**类比：**
- Java：`package com.example.app;` + `import com.example.app.Config;`。Java 靠目录结构和 `package` 声明，Python 靠 `__init__.py` 和 `import`。
- JavaScript：`export { ... } from './config.js'` + `import { getSettings } from './config.js'`。

**官方说法：** "The __init__.py files are required to make Python treat directories containing the file as packages. This prevents directories with a common name, such as string, unintentionally hiding valid modules that occur later on the module search path." —— https://docs.python.org/zh-cn/3/tutorial/modules.html#packages

**🌟 问答题：**
1. `__init__.py` 的作用是什么？（答案：标记目录是一个 Python 包，可以被导入）
2. `from app.core.config import get_settings` 中 `app.core.config` 是什么？（答案：模块路径，`app/core/config.py` 文件）
3. 相对导入 `from .config import get_settings` 里的点 `.` 是什么意思？（答案：当前包）
4. Python 3.3+ 没有 `__init__.py` 也能导入吗？（答案：可以，隐式命名空间包，但有 `__init__.py` 是最佳实践）
5. 为什么 `__init__.py` 可以是空的？（答案：它的主要作用是标记包，内容可选；有内容时可以简化外部导入路径）

---

### 3.19 类与继承 / `dataclass` / `TypedDict`

**项目中的代码：**

```python
# backend/app/core/security.py
class CurrentUser(BaseModel):
    user_id: str
    username: str
    department: str
    role: str

# backend/app/agents/office_assistant_graph.py
class GraphState(TypedDict, total=False):
    session_id: str
    query: str
    intent: str

# backend/app/models/knowledge.py
@dataclass
class DocumentChunk:
    chunk_id: str
    doc_id: str
    snippet: str
```

**类继承：**

```python
# BaseModel 是 Pydantic 提供的基类，自动做数据校验
class CurrentUser(BaseModel):
    user_id: str = Field(alias="sub")  # 自动校验 user_id 必须是字符串
```

**`@dataclass`：** 自动帮你生成 `__init__`、`__repr__`、`__eq__` 等方法，不用手写样板代码。

```python
# 不用 dataclass，要手写很多代码
class DocumentChunk:
    def __init__(self, chunk_id, doc_id, snippet):
        self.chunk_id = chunk_id
        self.doc_id = doc_id
        self.snippet = snippet
    def __repr__(self):
        return f"DocumentChunk(...)"

# 用 dataclass，一行搞定
@dataclass
class DocumentChunk:
    chunk_id: str
    doc_id: str
    snippet: str
    # __init__、__repr__、__eq__ 自动生成
```

**`TypedDict`：** 带类型提示的字典。底层还是普通 `dict`，但 IDE 会提示你键名和类型。

```python
# 普通 dict：IDE 不知道里面有什么键
state = {"query": "hello", "intent": "knowledge"}

# TypedDict：IDE 知道 session_id 是 str，知道有哪些键
class GraphState(TypedDict, total=False):
    session_id: str
    query: str
    intent: str

state: GraphState = {"query": "hello"}  # total=False 表示字段都是可选的
```

**类比：**
- Java：`class CurrentUser extends BaseModel`（继承）、Lombok `@Data`（自动生成 getter/setter/toString/equals）、`Map<String, Object>`（TypedDict 像带类型的 Map）。
- JavaScript：`class CurrentUser extends BaseModel`（继承），但没有直接对应 dataclass 和 TypedDict 的语法。

**官方说法：**
- dataclass: "This decorator adds special methods to user-defined classes, including __init__, __repr__, and __eq__." —— https://docs.python.org/zh-cn/3/library/dataclasses.html
- TypedDict: "Special construct to add type hints to a dictionary." —— https://docs.python.org/zh-cn/3/library/typing.html#typing.TypedDict

**🌟 问答题：**
1. `@dataclass` 帮你生成了哪些方法？（答案：`__init__`、`__repr__`、`__eq__`，可选 `__hash__`、`__lt__` 等）
2. `TypedDict` 和 `class` 有什么区别？（答案：TypedDict 底层是 dict，class 底层是对象；TypedDict 没有方法，只有类型提示）
3. `total=False` 在 `TypedDict` 里是什么意思？（答案：所有字段都是可选的，创建实例时可以不传某些键）
4. 为什么 `CurrentUser` 继承 `BaseModel` 而不是用 `@dataclass`？（答案：BaseModel 提供运行时校验、JSON 序列化、字段别名等更强大的功能）
5. Java 的 Lombok `@Data` 对应 Python 的什么？（答案：`@dataclass`，都自动生成构造方法、字符串表示、相等比较）

---

### 3.20 `Path` / `os.getenv` / 环境变量操作

**项目中的代码：**

```python
# backend/app/core/config.py
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
# __file__ 是当前文件路径
# .resolve() 转成绝对路径
# .parent.parent 往上退两级（从 config.py → core → app → backend）

ENV_FILE = BACKEND_ROOT / ".env"
# / 运算符拼接路径，自动处理 Windows 的 \ 和 Linux 的 /

# 检查环境变量
if os.getenv("TONGTONG_TESTING") == "1":
    settings = Settings(_env_file=None)
```

**`pathlib.Path`：** 面向对象的路径操作，比字符串拼接更安全。

```python
from pathlib import Path

# 创建路径
p = Path("/home/user/docs")

# 拼接子路径（用 / 运算符！不是 +）
sub = p / "file.txt"           # Path('/home/user/docs/file.txt')

# 获取路径信息
sub.name                       # 'file.txt'
sub.stem                       # 'file'
sub.suffix                     # '.txt'
sub.parent                     # Path('/home/user/docs')

# 检查存在性
sub.exists()                   # True / False
sub.is_file()                  # True / False
```

**`os.getenv(key, default)`：** 读取环境变量，不存在时返回默认值。

```python
import os

# 读取环境变量
api_key = os.getenv("OPENAI_API_KEY")
# 等价于 os.environ.get("OPENAI_API_KEY")

# 带默认值
port = os.getenv("APP_PORT", "8000")  # 没设置就返回 "8000"

# 和 os.environ 的区别
os.getenv("KEY")       # 安全，不存在返回 None
os.environ["KEY"]      # 不安全，不存在抛 KeyError
```

**类比：**
- Java：`Path.of("/home/user/docs").resolve("file.txt")`、`System.getenv("KEY")` 或 `System.getProperty("key")`。
- JavaScript：`path.join("/home/user/docs", "file.txt")`、`process.env.KEY`。

**官方说法：**
- pathlib: "This module offers classes representing filesystem paths with semantics appropriate for different operating systems." —— https://docs.python.org/zh-cn/3/library/pathlib.html
- os.getenv: "Return the value of the environment variable key if it exists, or default if it doesn't." —— https://docs.python.org/zh-cn/3/library/os.html#os.getenv

**🌟 问答题：**
1. `Path("/a") / "b" / "c"` 的结果是什么？（答案：`Path('/a/b/c')`，用 `/` 运算符拼接路径）
2. `Path(__file__).resolve().parent` 是什么意思？（答案：获取当前文件所在目录的绝对路径）
3. `os.getenv("KEY")` 和 `os.environ["KEY"]` 的区别？（答案：`getenv` 不存在返回 None；`environ[]` 不存在抛 KeyError）
4. 为什么项目中用 `Path` 而不是字符串拼接路径？（答案：`Path` 自动处理 Windows `\` 和 Linux `/` 的差异，更安全）
5. `os.getenv("TONGTONG_TESTING") == "1"` 这段代码在项目中的作用？（答案：判断是否处于测试模式，测试时跳过 `.env` 文件读取）

---

> **第三节完。** 以上 20 个语法点覆盖了本项目后端代码中 95% 以上的 Python 语法。如果你把这些问答题都做对了，说明你已经能读懂这个项目的 Python 代码了。接下来可以进入第四节，看代码是怎么组织的。
## 四、项目目录结构与数据流

### 4.1 目录树

```
backend/
├── app/
│   ├── __init__.py
│   ├── main.py              ← FastAPI 入口，注册路由和中间件
│   ├── core/                ← 基础设施层（配置、数据库、LLM、安全、流式）
│   │   ├── config.py        ← 配置中心（pydantic-settings）
│   │   ├── database.py      ← 数据库连接（SQLAlchemy + SQLite/PostgreSQL）
│   │   ├── lifespan.py      ← 应用生命周期（启动/关闭钩子）
│   │   ├── llm.py           ← 大模型工厂（OpenAI / Anthropic 双供应商）
│   │   ├── security.py      ← JWT 认证 + 密码哈希
│   │   ├── middleware.py    ← 请求日志 + 异常兜底
│   │   ├── streaming.py     ← SSE 流式输出协议
│   │   └── logging.py       ← 日志脱敏
│   ├── models/              ← 数据模型（Pydantic BaseModel）
│   │   ├── domain.py        ← 领域模型（IntentClassification、GraphBlueprint 等）
│   │   ├── auth.py          ← 认证相关模型
│   │   ├── knowledge.py     ← 知识库模型
│   │   ├── knowledge_retrieval.py  ← RAG 检索模型（CitationItem、RetrievalDebugTrace 等）
│   │   ├── artifacts.py     ← 前端卡片模型（WeatherArtifact、DateArtifact）
│   │   └── ...
│   ├── chains/              ← LangChain 链（纯 LLM 调用逻辑）
│   │   ├── intent_chain.py  ← 意图分类链
│   │   ├── rag_chain.py     ← RAG 检索链（新的 retrieval pipeline）
│   │   ├── grading_chain.py ← 检索质量评估链
│   │   ├── planner_chain.py ← 写作规划链
│   │   └── response_chain.py ← 最终答案生成链
│   ├── nodes/               ← LangGraph 节点（业务逻辑 + 状态读写）
│   │   ├── intent_router_node.py   ← 意图路由
│   │   ├── knowledge_rag_node.py   ← 知识库检索
│   │   ├── grader_node.py          ← 检索评估
│   │   ├── web_search_node.py      ← 联网搜索
│   │   ├── auth_check_node.py      ← 权限检查
│   │   ├── salary_query_node.py    ← 薪酬查询
│   │   ├── personal_info_node.py   ← 个人信息查询
│   │   ├── travel_booking_node.py  ← 商旅预订
│   │   ├── planner_node.py         ← 写作规划
│   │   ├── generate_node.py        ← 答案生成
│   │   └── hallucination_check_node.py ← 幻觉检查
│   ├── services/            ← 业务服务（具体实现）
│   │   ├── ingestion/       ← 文档解析与切分
│   │   ├── rag/             ← RAG 核心服务（检索、重排、改写）
│   │   ├── auth_service.py
│   │   ├── business_db_service.py
│   │   ├── chat_service.py
│   │   ├── knowledge_service.py
│   │   ├── weather_extractor.py
│   │   ├── web_search_service.py
│   │   └── ...
│   ├── agents/              ← LangGraph 工作流编排
│   │   └── office_assistant_graph.py  ← 主对话图
│   ├── api/                 ← HTTP 接口层
│   │   └── routes/
│   │       ├── chat.py      ← 对话接口（SSE 流式）
│   │       ├── auth.py      ← 登录/注册接口
│   │       ├── knowledge.py ← 知识库管理接口
│   │       └── ...
│   ├── tools/               ← 工具函数（供 LangChain Tool 调用）
│   │   ├── postgres_tool.py
│   │   ├── personal_info_tool.py
│   │   └── travel_api_tool.py
│   ├── vectorstore/         ← 向量存储封装
│   │   └── milvus_client.py ← Milvus 客户端
│   └── utils/               ← 通用工具
├── data/                    ← 本地数据文件（SQLite、JSON、上传文件）
├── tests/                   ← 测试用例
├── main.py                  ← 启动入口（调用 uvicorn）
└── requirements.txt         ← 依赖清单
```

**模块依赖关系（谁依赖谁）：**

```
core（最底层，被所有人依赖）
    ├── config.py      ← 被 database.py、llm.py、security.py、所有 services 依赖
    ├── database.py    ← 被 services 依赖
    ├── llm.py         ← 被 chains 依赖
    ├── security.py    ← 被 api/routes 依赖
    ├── streaming.py   ← 被 agents、api/routes 依赖
    └── lifespan.py    ← 被 main.py 依赖

models（数据定义，被所有人依赖）
    ├── domain.py      ← 被 chains、nodes、agents 依赖
    ├── auth.py        ← 被 core/security.py、api/routes 依赖
    └── knowledge*.py  ← 被 services、chains 依赖

services（业务实现）
    ├── 被 nodes 调用
    └── 被 api/routes 直接调用（如知识库管理接口）

chains（LLM 调用）
    └── 被 nodes 调用

nodes（工作流步骤）
    └── 被 agents 编排

agents（工作流编排）
    └── 被 api/routes 调用

api/routes（HTTP 接口）
    └── 被 main.py 注册
```

**依赖原则：** `core` → `models` → `services`/`chains` → `nodes` → `agents` → `api`。上层可以依赖下层，下层不能反向依赖上层。

### 4.2 请求生命周期

一次对话请求进来，后端怎么处理：

```
用户发消息
    ↓
前端 POST /api/chat
    ↓
FastAPI 路由层（api/routes/chat.py）
    - 解析请求体（query、session_id）
    - 从 Header 取 JWT，解析出 CurrentUser
    - 创建 SSEStreamer（流式输出器）
    ↓
LangGraph 工作流（agents/office_assistant_graph.py）
    - 调用 get_office_assistant_graph().invoke()
    - 图开始流转，逐个节点执行
    ↓
节点层（nodes/*.py）
    intent_router_node  → 判断用户想干什么
        ↓
    按意图分支：
        knowledge → knowledge_rag_node → grader_node → [generate_node | web_search_node]
        salary/personal → auth_check_node → [salary_query_node | personal_info_node] → generate_node
        travel → travel_booking_node → generate_node
        chitchat/direct_write/web_research_write → planner_node → generate_node
        ↓
    generate_node → 整合所有信息，流式生成答案
    ↓
SSE 推送 → 前端逐字显示
```

### 4.3 核心数据流

**状态（State）流转：**

LangGraph 的 `GraphState` 是一个 `TypedDict`，所有节点共享。关键字段：

```python
class GraphState(TypedDict, total=False):
    session_id: str           # 会话 ID
    query: str                # 用户原始问题
    current_user: CurrentUser # 当前登录用户
    client_ip: str | None     # 用户 IP（天气定位用）
    intent: str               # 意图（knowledge/salary/personal/...）
    confidence: float         # 意图置信度
    candidate_intents: list[str]  # 候选意图
    retrieved_docs: list[dict]    # 检索到的文档
    draft_answer: str         # 检索生成的草稿答案
    structured_data: dict     # 结构化数据（薪酬、个人信息、商旅订单）
    artifacts: list[dict]     # 前端卡片（天气卡片、日期卡片）
    sources: list[dict]       # 来源引用
    final_answer: str         # 最终答案
    relevant: bool            # 检索结果是否足够
```

每个节点读取自己需要的字段，写入新的字段。下一个节点继续读取。

---

## 五、核心基础设施层（core）——最重要

### 5.1 `main.py`：FastAPI 应用入口

**文件位置：** `backend/app/main.py`

**干什么：** 创建 FastAPI 应用实例，注册路由、中间件、生命周期钩子。

**核心代码结构：**

```python
from fastapi import FastAPI
from app.core.lifespan import app_lifespan
from app.api.routes import chat, auth, knowledge

app = FastAPI(lifespan=app_lifespan)  # 绑定生命周期钩子

# 注册路由
app.include_router(chat.router, prefix="/api")
app.include_router(auth.router, prefix="/api")
app.include_router(knowledge.router, prefix="/api")

# 注册中间件
app.add_middleware(RequestLoggingMiddleware)
app.add_exception_handler(Exception, global_exception_handler)
```

**关键技术点：**
- `lifespan=app_lifespan`：FastAPI 2.0 的生命周期上下文管理器，启动时执行初始化，关闭时执行清理。
- `app.include_router()`：模块化注册路由，每个模块（chat/auth/knowledge）有自己的 router。

**启动顺序：**

```
1. uvicorn 启动，加载 main.py
2. 创建 FastAPI(app) 实例，触发 lifespan 启动阶段
   ├── ensure_business_database()     创建 SQLite 样例数据
   ├── get_business_database_service() 初始化业务数据库服务
   ├── get_knowledge_service().rebuild_index() 重建知识库索引
   └── logger.info("应用启动...")
3. lifespan yield，开始接收 HTTP 请求
4. 收到 SIGTERM / Ctrl+C，触发 lifespan 关闭阶段
   └── logger.info("应用关闭...")
```

**官方文档**：https://fastapi.tiangolo.com/tutorial/bigger-applications/

### 5.2 `config.py`：配置中心

**文件位置：** `backend/app/core/config.py`

**干什么：** 统一管理所有配置参数，从 `backend/.env` 文件和环境变量读取。

**核心类：** `Settings(BaseSettings)`

```python
class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_ROOT / ".env",      # 从 backend/.env 读取
        env_file_encoding="utf-8",
        extra="ignore",                       # 不认识的字段忽略
        case_sensitive=False,                 # 大小写不敏感
    )
    
    app_name: str = "企业智能办公助手"
    app_port: int = 8000
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    # ... 其他字段
```

**配置来源优先级（第34-61行）：**

```python
@classmethod
def settings_customise_sources(cls, ...):
    return (
        init_settings,        # 1. 代码直接传的参数（最高优先）
        dotenv_settings,      # 2. backend/.env 文件
        env_settings,         # 3. 系统环境变量
        file_secret_settings, # 4. secrets 文件（最低优先）
    )
```

为什么把 `dotenv` 放在 `env` 前面？因为开发时 shell 里经常残留旧的环境变量，导致"明明改了 `.env` 却不生效"。这里强制 `.env` 优先。

**缓存（第286-298行）：**

```python
@lru_cache
def get_settings() -> Settings:
    if os.getenv("TONGTONG_TESTING") == "1":
        settings = Settings(_env_file=None)  # 测试时忽略 .env
    else:
        settings = Settings()
    settings.ensure_directories()
    settings.apply_runtime_env()
    return settings
```

- `@lru_cache`：第一次调用创建对象，之后直接返回缓存，避免重复解析 `.env`。
- 测试时设 `TONGTONG_TESTING=1` 可以忽略本地 `.env`，防止个人配置污染测试结果。

**完整的 `.env` 示例文件：**

```bash
# === 应用基础 ===
APP_NAME=企业智能办公助手
APP_PORT=8000
APP_TIMEZONE=Asia/Shanghai
FRONTEND_URL=http://localhost:5173

# === LLM（至少配一个）===
ANTHROPIC_API_KEY=sk-ant-xxx
ANTHROPIC_MODEL=claude-3-5-sonnet-latest
OPENAI_API_KEY=sk-xxx
OPENAI_MODEL=gpt-4o

# === Embedding（知识库需要）===
OPENAI_EMBEDDING_MODEL=text-embedding-3-small

# === 数据库（本地开发可留空，自动用 SQLite）===
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_DB=ruirui
POSTGRES_USER=ruirui
POSTGRES_PASSWORD=ruirui

# === 向量库 ===
MILVUS_HOST=localhost
MILVUS_PORT=19530

# === 联网搜索（可选）===
BOCHA_API_KEY=bp-xxx
```

**配置校验规则：**

```python
# Pydantic 自动校验示例
app_port: int = 8000           # 传入 "abc" → ValidationError: 不是有效整数
cors_origins: list[str] = ...  # 传入 "http://localhost" → 自动包成列表
intent_confidence_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
# 传入 1.5 → ValidationError: 必须 <= 1.0
```

**Property 方法（计算属性）：**

```python
@property
def active_llm_provider(self) -> str:
    """自动判断用 OpenAI 还是 Anthropic。"""
    explicit = self.llm_provider.strip().lower()
    if explicit in {"openai", "anthropic"}:
        return explicit
    if self.anthropic_enabled:
        return "anthropic"
    if self.openai_enabled:
        return "openai"
    return ""
```

调用：`settings.active_llm_provider`（像属性一样访问，但底层是方法计算）。

**举一反三：** 这套配置模式可以复用到任何 Python 项目。`pydantic-settings` 自动处理 `.env` 解析、类型转换、默认值，比手动 `os.getenv()` 优雅得多。

### 5.3 `database.py`：数据库连接

**文件位置：** `backend/app/core/database.py`

**干什么：** 创建 SQLite 样例数据库，提供 SQLAlchemy Engine 工厂。

**注意：** 这个项目的业务数据（用户、薪酬）存在 SQLite/PostgreSQL，但**不是用 ORM 映射的**。代码里直接写原生 SQL：

```python
# SQLite 路径
cursor.execute("SELECT * FROM employees WHERE user_id = ?", (user_id,))

# PostgreSQL 路径
connection.execute(text("SELECT * FROM employees WHERE user_id = :user_id"), {"user_id": user_id})
```

**为什么不用 SQLAlchemy ORM？**

这个项目是 demo 级别，表结构简单（就两张表：employees、payroll_records），直接写 SQL 更直观。如果是复杂业务，应该用 ORM 的 `declarative_base` + `Session` 模式。

**连接池配置（生产环境必配）：**

```python
# SQLAlchemy 2.0 连接池参数
create_engine(
    database_url,
    future=True,
    pool_size=5,              # 常驻连接数
    max_overflow=10,          # 峰值时额外开的连接数
    pool_timeout=30,          # 等连接的最大秒数
    pool_recycle=3600,        # 连接多久回收一次（防数据库端超时断开）
    pool_pre_ping=True,       # 用之前 ping 一下，死连接自动重连
)
```

**为什么选 PostgreSQL（不选 MySQL / MongoDB / SQLite）：**

| 维度 | PostgreSQL | MySQL | MongoDB | SQLite |
|---|---|---|---|---|
| **关系型** | 是 | 是 | 否（文档型） | 是（文件型） |
| **JSON 支持** | JSONB（原生、可索引） | JSON（8.0+，较弱） | 原生（就是 JSON） | 无 |
| **扩展能力** | pgvector、全文检索等 | 较少 | 无（本身灵活） | 无 |
| **并发性能** | 高 | 高 | 高 | 低（写串行） |
| **运维复杂度** | 中 | 低 | 中 | 极低 |
| **Python 驱动** | psycopg/asyncpg 极成熟 | PyMySQL 稳定 | pymongo 稳定 | 内置 |
| **适用场景** | 复杂查询、JSON 数据 | 传统 Web、LAMP 栈 | 非结构化、快速迭代 | 本地、测试、嵌入式 |

**设计思路：** 这个项目业务数据简单（两张表），但知识库元数据需要 JSONB 存储（文档权限、标签等）。PostgreSQL 的 JSONB 可以像普通字段一样查询和建索引，MySQL 的 JSON 功能弱一些。MongoDB 适合非结构化数据但 JOIN 弱。SQLite 只用于本地开发。

**为什么 SQLite 也留着：** 本地开发零配置，`python main.py` 直接跑，不需要装 PostgreSQL。`business_db_backend="auto"` 自动判断：有 PG 配置就连 PG，没有就降级到 SQLite。

**SQLite 的限制：**
- 不支持多线程写入（写操作串行）。
- 没有连接池概念（`poolclass=NullPool`）。
- 生产环境必须切 PostgreSQL。

**异步数据库（预留扩展）：**

```python
# SQLAlchemy 2.0 异步模式（当前项目未使用，但已预留）
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession

async_engine = create_async_engine(
    "postgresql+asyncpg://user:pass@localhost/db",
    future=True,
)

async with AsyncSession(async_engine) as session:
    result = await session.execute(select(Employees))
```

**SQLite vs PostgreSQL 切换逻辑：**

```python
# config.py 里的自动判断
business_db_backend: str = "auto"  # auto / sqlite / postgres

# database.py 里的使用
def get_sqlite_connection():
    ensure_business_database()
    connection = sqlite3.connect(get_settings().business_db_path)
    connection.row_factory = sqlite3.Row  # 让查询结果可以用列名访问
    yield connection
```

**坑：** SQLite 默认查询结果只能用索引访问（`row[0]`），设了 `row_factory = sqlite3.Row` 后可以用列名（`row["user_id"]`）。

### 5.4 `lifespan.py`：应用生命周期

**文件位置：** `backend/app/core/lifespan.py`

**干什么：** 应用**启动时**初始化数据库、加载知识库索引；**关闭时**打日志。

```python
@asynccontextmanager
async def app_lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    ensure_business_database()           # 1. 创建/更新 SQLite 样例数据
    get_business_database_service()      # 2. 初始化业务数据库服务
    get_knowledge_service().rebuild_index()  # 3. 重建知识库向量索引
    logger.info("应用启动：%s，环境=%s", settings.app_name, settings.app_env)
    yield                                # ← 应用运行期间
    logger.info("应用关闭：%s", settings.app_name)
```

**官方术语：** `asynccontextmanager` 是 Python 的异步上下文管理器。`yield` 之前的代码在启动时执行，`yield` 之后的代码在关闭时执行。

**类比：**
- Java：`@PostConstruct` + `@PreDestroy`
- JS：`server.listen()` 前的初始化 + `process.on('SIGTERM')` 的清理

**关键技术点：**
- `ensure_business_database()`：如果 SQLite 文件不存在，创建表并插入 seed 数据。
- `rebuild_index()`：把 `backend/data/seed_docs/` 里的文档解析、切块、写入 Milvus。

**启动初始化检查清单：**

```
启动时检查（按顺序）：
□ .env 文件存在且可读
□ SQLite 数据库目录存在（backend/data/）
□ employees 表和 payroll_records 表有数据
□ Milvus 服务可达（ping localhost:19530）
□ 知识库集合存在（enterprise_knowledge）
□ seed_docs 目录下的文档已索引
□ LLM API key 有效（至少一个供应商可用）
```

**坑：** `rebuild_index()` 在启动时执行，如果文档很多，启动会变慢。生产环境应该改为后台任务或预热脚本。

### 5.5 `llm.py`：大模型工厂

**文件位置：** `backend/app/core/llm.py`

**干什么：** 按配置创建聊天模型（OpenAI 或 Anthropic），支持**双模型策略**。

**三个工厂函数：**

| 函数 | 用途 | 模型 | temperature | streaming |
|---|---|---|---|---|
| `get_chat_model()` | 生成最终答案 | 主模型（Claude Sonnet / GPT-4o） | 0.1 | 可选 |
| `get_utility_chat_model()` | 意图分类、grading、抽取 | utility 模型（Haiku / GPT-4o-mini） | 0 | 关闭 |
| `get_embeddings_model()` | 向量化文档 | text-embedding-3-small | - | - |

**双模型策略的核心逻辑：**

```python
# 主模型：贵但强，给最终答案用
get_chat_model(streaming=True)  # Claude 3.5 Sonnet，~25s/次

# Utility 模型：快但便宜，给小任务用
get_utility_chat_model()  # Claude Haiku / GPT-4o-mini，~1-2s/次
```

为什么分两层？意图分类、grading、字段抽取都是"高频 + 短输出 + 要确定性"的调用，用顶配模型等于让用户每次等 25 秒"思考下你想干啥"。切到 utility tier 后单次 1-2 秒，体感立刻顺。

**Thinking 模式（Anthropic 特有）：**

```python
if enable_thinking and settings.anthropic_thinking_budget > 0:
    anthropic_kwargs["thinking"] = {
        "type": "enabled",
        "budget_tokens": settings.anthropic_thinking_budget,  # 默认 4000
    }
    anthropic_kwargs["temperature"] = 1.0  # Anthropic 协议要求
    anthropic_kwargs["max_tokens"] = max(
        settings.anthropic_max_tokens,       # 默认 8192
        settings.anthropic_thinking_budget + 2048,
    )
```

- `thinking`：让 Claude 3.7 在回答前先内部推理，适合复杂问题。
- `budget_tokens`：最多花多少 token 在思考上。
- `max_tokens`：thinking + 答案的总上限，必须严格大于 `budget_tokens`。
- 意图分类、grading 等需要确定性 JSON 输出的链路**不开 thinking**。

**模型选择决策树：**

```
开始
  ↓
配了 ANTHROPIC_API_KEY？
  ├─ 是 → 配了 ANTHROPIC_UTILITY_MODEL？
  │         ├─ 是 → 主模型用 anthropic_model，utility 用 anthropic_utility_model
  │         └─ 否 → utility 回退到 anthropic_model
  └─ 否 → 配了 OPENAI_API_KEY？
            ├─ 是 → 主模型用 openai_model，utility 用 openai_utility_model
            └─ 否 → LLM 不可用，所有链路 fallback
```

**供应商对比：**

| 维度 | OpenAI | Anthropic |
|---|---|---|
| **主模型** | GPT-4o | Claude 3.5 Sonnet |
| **Utility 模型** | GPT-4o-mini | Claude 3.5 Haiku |
| **Thinking** | 不支持 | Claude 3.7+ 支持 extended thinking |
| **Embedding** | text-embedding-3-small | 不提供 |
| **国内访问** | 需代理或 Azure | 需代理或 MiniMax 网关 |
| **价格（相对）** | 中等 | 较贵（但 reasoning 能力强） |

**官方文档**：
- ChatOpenAI: https://python.langchain.com/docs/integrations/chat/openai/
- ChatAnthropic: https://python.langchain.com/docs/integrations/chat/anthropic/

### 5.6 `security.py`：安全认证

**文件位置：** `backend/app/core/security.py`

**干什么：** JWT 签发与验证、密码哈希与校验。

**密码哈希（passlib）：**

```python
from passlib.hash import pbkdf2_sha256

def hash_password(password: str) -> str:
    return pbkdf2_sha256.hash(password)  # 生成随机盐 + 哈希

def verify_password(password: str, password_hash: str) -> bool:
    return pbkdf2_sha256.verify(password, password_hash)  # 校验
```

**JWT 签发（python-jose）：**

```python
from jose import jwt

def create_access_token(data: dict[str, Any]) -> str:
    expires_at = datetime.now(UTC) + timedelta(minutes=120)  # 2小时过期
    payload = {**data, "token_type": "access", "exp": int(expires_at.timestamp())}
    return jwt.encode(payload, "secret-key", algorithm="HS256")
```

**JWT 验证：**

```python
def decode_access_token(token: str) -> CurrentUser:
    payload = jwt.decode(token, "secret-key", algorithms=["HS256"])
    # 检查 token_type 是不是 "access"
    # 转成 CurrentUser 对象
```

**双密钥设计：**
- `jwt_secret_key`：签发 access token
- `jwt_refresh_secret_key`：签发 refresh token（分开更安全，一个泄露不影响另一个）

**CurrentUser 模型：**

```python
class CurrentUser(BaseModel):
    user_id: str = Field(alias="sub")   # JWT 里用户 ID 字段叫 "sub"
    username: str
    name: str
    role: str       # employee / manager / hr_admin / knowledge_admin
    department: str
    manager_id: str | None = None
```

`alias="sub"` 的作用：JWT 标准里用户标识字段叫 `sub`（subject），但代码里叫 `user_id`。Pydantic 自动做映射。

**安全最佳实践：**

```
1. JWT 密钥
   - 生产环境用 256 位随机字符串：openssl rand -hex 32
   - access_key 和 refresh_key 必须不同
   - 密钥不要提交到 git（已加入 .gitignore）

2. 密码存储
   - 永远存哈希，不存明文
   - pbkdf2_sha256 默认 29 万次迭代，足够安全
   - 不要自己写哈希算法

3. Token 刷新机制
   - access_token: 2 小时（短，安全）
   - refresh_token: 7 天（长，但只用来换 access_token）
   - 用户修改密码后，所有 refresh_token 应失效

4. 传输安全
   - 生产环境必须 HTTPS
   - JWT 放在 HttpOnly Cookie 比放 LocalStorage 更安全（防 XSS）
```

**坑：**
- 生产环境必须把 `jwt_secret_key` 改成随机长字符串，不能用默认值 `"ruirui-access-secret"`。
- `access_token` 2 小时过期，`refresh_token` 7 天过期。access token 过期后，前端用 refresh token 换新的。

### 5.7 `middleware.py`：中间件

**文件位置：** `backend/app/core/middleware.py`

**干什么：** 记录请求日志、统一异常响应。

```python
class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        started_at = time.perf_counter()
        response = await call_next(request)  # 执行后续处理
        elapsed_ms = (time.perf_counter() - started_at) * 1000
        logger.info("%s %s -> %s (%.2fms)", request.method, request.url.path, response.status_code, elapsed_ms)
        return response
```

**异常兜底：**

```python
async def global_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("未处理异常：%s", exc)
    return JSONResponse(status_code=500, content={"message": "服务暂时不可用，请稍后重试。"})
```

任何没 catch 住的异常都会走到这里，返回统一的 500 错误，不会暴露内部堆栈。

### 5.8 `streaming.py`：SSE 流式输出

**文件位置：** `backend/app/core/streaming.py`

**干什么：** 实现 SSE（Server-Sent Events）协议，让前端能看到"打字效果"。

**SSE 是什么：**

HTTP 的一种推送技术，服务器可以持续向客户端发送数据，不用客户端轮询。格式：

```
data: {"type":"token","content":"你"}\n\n
data: {"type":"token","content":"好"}\n\n
data: {"type":"done"}\n\n
```

**StreamEvent 数据结构：**

```python
@dataclass
class StreamEvent:
    type: str        # token / status / progress / trace / source / artifact / error / done
    payload: dict    # 具体数据
```

**事件类型：**

| type | 用途 | 前端效果 |
|---|---|---|
| `token` | 逐字推送答案 | 打字效果 |
| `thinking` | 推送思考过程 | 可折叠的思考块 |
| `status` | 节点状态变化 | "检索知识库中…" → 对勾 |
| `progress` | 步骤内部进展 | "已检索到 3 条相关文档" |
| `trace` | 处理轨迹 | 可展开查看详细流程 |
| `source` | 来源引用 | 底部显示引用文档 |
| `artifact` | 结构化卡片 | 天气卡片、日期卡片 |
| `error` | 错误信息 | 红色错误提示 |
| `done` | 完成标记 | 停止接收 |

**前端接收示例（JavaScript）：**

```javascript
const eventSource = new EventSource('/api/chat');
// 实际项目中用 POST + fetch + ReadableStream，SSE 原生只支持 GET
// 这里用 fetch + reader 模拟：

const response = await fetch('/api/chat', {
  method: 'POST',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({query: '你好', session_id: '123'})
});

const reader = response.body.getReader();
const decoder = new TextDecoder();

while (true) {
  const {done, value} = await reader.read();
  if (done) break;

  const chunk = decoder.decode(value);
  // chunk 格式: "data: {...}\n\ndata: {...}\n\n"
  const lines = chunk.split('\n\n');

  for (const line of lines) {
    if (line.startsWith('data: ')) {
      const event = JSON.parse(line.slice(6));

      if (event.type === 'token') {
        appendText(event.content);        // 逐字显示
      } else if (event.type === 'status') {
        updateSpinner(event.step, event.state);  // 更新步骤状态
      } else if (event.type === 'artifact') {
        renderCard(event.artifact);       // 渲染天气/日期卡片
      } else if (event.type === 'error') {
        showError(event.message);         // 显示错误
      } else if (event.type === 'done') {
        closeStream();                    // 关闭连接
      }
    }
  }
}
```

**SSEStreamer 的使用流程：**

```python
# 1. 创建 streamer
streamer = SSEStreamer()

# 2. 在 LangGraph 节点里推送事件
await streamer.push_status(step="retrieve", label="检索知识库", state="running")
await streamer.push_token("你")  # 逐字推送
await streamer.push_token("好")
await streamer.push_done()  # 标记完成

# 3. FastAPI 路由里用 StreamingResponse 返回
from fastapi.responses import StreamingResponse
return StreamingResponse(streamer.iter_sse(), media_type="text/event-stream")
```

**关键技术点：**
- `asyncio.Queue`：线程安全的异步队列，生产者和消费者解耦。
- `yield`：生成器，每次 `yield` 一段 SSE 数据，FastAPI 自动发给客户端。
- `ensure_ascii=False`：JSON 里中文不转义，减少字节数。

**官方文档**：https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events

---

## 六、LangGraph 工作流编排——最重要

### 6.1 为什么选 LangGraph

**LangGraph 和 LangChain 的区别：**

- **LangChain**：链式调用（Chain），数据单向流动，像流水线。适合简单任务（prompt → llm → parser）。
- **LangGraph**：图式编排（Graph），支持**循环**和**条件分支**，像状态机。适合复杂对话（意图判断 → 检索 → 评估 → 可能重试）。

**官方定义：** LangGraph 是"构建有状态、多智能体应用的框架"，核心特性是**循环**（cycles）和**人工介入**（human-in-the-loop）。

### 6.2 状态定义

```python
class GraphState(TypedDict, total=False):
    session_id: str
    query: str
    current_user: CurrentUser
    intent: str
    confidence: float
    candidate_intents: list[str]
    retrieved_docs: list[dict[str, Any]]
    draft_answer: str
    structured_data: dict[str, Any]
    artifacts: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    outline: str
    final_answer: str
    relevant: bool
    grounded: bool
```

`TypedDict` 是 Python 的类型字典，带字段名和类型提示，但底层还是普通 dict。

`total=False` 表示所有字段都是可选的，节点可以只返回部分字段，LangGraph 会自动合并到状态中。

**状态持久化（Checkpointer）：**

```python
# 编译时传入 checkpointer
graph = builder.compile(checkpointer=InMemorySaver(), name="office_assistant_graph")
```

| Checkpointer 类型 | 存储位置 | 适用场景 |
|---|---|---|
| `InMemorySaver` | 内存 | 单机、开发环境、不要求持久化 |
| `SqliteSaver` | SQLite 文件 | 小型部署、需要断点续传 |
| `PostgresSaver` | PostgreSQL | 生产环境、多实例共享状态 |

**这个项目用 `InMemorySaver` 的原因：** 对话状态只在单次请求内有效，不需要跨请求持久化。session 级别的历史由 `chat_service.py` 单独管理。

**状态字段的生命周期：**

```
START:   session_id, query, current_user, client_ip（由路由层注入）
         ↓
intent_router_node:  +intent, +confidence, +candidate_intents
         ↓
knowledge_rag_node:  +retrieved_docs, +draft_answer, +sources
         ↓
grader_node:         +relevant, +retrieval_score
         ↓
generate_node:       +final_answer, +artifacts
         ↓
END:    所有字段随请求结束释放（InMemorySaver 不持久化）
```

### 6.3 节点编排

**图的构建过程：**

```python
builder = StateGraph(GraphState, context_schema=GraphRuntimeContext)

# 注册节点
builder.add_node("intent_router_node", _with_status(intent_router_node, step="intent", label="理解需求"))
builder.add_node("knowledge_rag_node", _with_status(knowledge_rag_node, step="retrieve", label="检索知识库"))
# ... 其他节点

# 注册边
builder.add_edge(START, "intent_router_node")
builder.add_conditional_edges("intent_router_node", route_by_intent, {...})
# ... 其他边

# 编译
graph = builder.compile(checkpointer=InMemorySaver(), name="office_assistant_graph")
```

**`_with_status` 包装器：**

每个节点都被 `_with_status` 包了一层，作用是：
1. 节点执行前：`push_status(step="intent", state="running")`
2. 节点执行后：`push_status(step="intent", state="done")`
3. 异常时：也会 push `done`，避免前端 spinner 卡死

这是**前端实时显示"现在在干什么"**的关键机制。

### 6.4 条件路由

**第一层路由：按意图分流**

```python
def route_by_intent(state: dict) -> str:
    mapping = {
        "knowledge": "knowledge_rag_node",
        "salary": "auth_check_node",
        "personal": "auth_check_node",
        "travel": "travel_booking_node",
        "web_research_write": "web_search_node",
        "direct_write": "planner_node",
        "chitchat": "planner_node",
        "clarify": "planner_node",
    }
    return mapping.get(state.get("intent", "clarify"), "planner_node")
```

**第二层路由：权限检查后的分流**

```python
def route_after_auth(state: dict) -> str:
    if not state.get("permission_allowed"):
        return "generate_node"  # 生成拒绝消息
    intent = state.get("intent")
    if intent == "salary":
        return "salary_query_node"
    if intent == "personal":
        return "personal_info_node"
    return "generate_node"
```

**第三层路由：检索评估后的分流**

```python
def route_after_grade(state: dict) -> str:
    return "generate_node" if state.get("relevant") else "web_search_node"
```

**第四层路由：幻觉检查后的分流**

```python
def route_after_hallucination_check(state: dict) -> str:
    retry = state.get("retry_count", 0)
    if not state.get("grounded") and retry < 2:
        return "generate_node"  # 重试生成
    return END  # 结束
```

**完整流程图：**

```
START
  ↓
intent_router_node（理解需求）
  ↓
├─ knowledge ──→ knowledge_rag_node（检索知识库）
│                   ↓
│                 grader_node（评估检索结果）
│                   ↓
│                 ├─ relevant=True ──→ generate_node
│                 └─ relevant=False ─→ web_search_node ─→ generate_node
│
├─ salary/personal ─→ auth_check_node（权限检查）
│                       ↓
│                     ├─ 有权限 ──→ [salary_query_node | personal_info_node] ─→ generate_node
│                     └─ 无权限 ──→ generate_node（拒绝消息）
│
├─ travel ───────→ travel_booking_node ─→ generate_node
│
├─ web_research_write ─→ web_search_node ─→ generate_node
│
└─ chitchat/direct_write/clarify ─→ planner_node ─→ generate_node
                                              ↓
                                        hallucination_check_node
                                              ↓
                                            ├─ grounded=False + retry<2 ─→ 重试 generate_node
                                            └─ 其他 ──→ END
```

---

## 七、RAG 检索链路——最重要

### 7.1 整体流程

RAG（Retrieval-Augmented Generation，检索增强生成）是这个项目的核心能力。完整流程：

```
用户提问
  ↓
Query Rewrite（查询改写）← 可选
  ↓
ACL Filter（权限过滤）← 根据用户身份过滤可见文档
  ↓
Hybrid Retrieval（混合检索）
  ├─ Dense（向量相似度搜索，Milvus）
  └─ Sparse（本地 BM25 词法匹配）
  ↓
RRF Merge（RRF 排名融合）
  ↓
Rerank（重排序）
  ↓
Citation Builder（引用构建）
  ↓
Grounded Answer（基于检索结果生成带引用的答案）
```

### 7.2 查询改写（Query Rewrite）

**为什么需要改写：** 用户问"年假怎么休"，知识库里写的是"员工年假管理制度"，向量搜索可能找不到。改写后变成"员工年假管理制度、年假休假规定"，提高召回率。

**实现要点：**
- 提取关键词（最多 5 个，过滤停用词）
- 改写黑名单：工号、编码等精确查询不改写
- 失败重试：最多重试 1 次
- HyDE（Hypothetical Document Embeddings）：特定场景下生成假设答案再检索

### 7.3 混合检索

**Dense 检索（向量相似度）：**

```python
# Milvus 向量搜索
results = milvus_client.search(
    collection_name="enterprise_knowledge",
    data=[query_embedding],  # 查询向量
    limit=top_k,
    filter=acl_expression,   # ACL 过滤条件
)
```

**Embedding 参数：**

| 参数 | 值 | 说明 |
|---|---|---|
| 模型 | `text-embedding-3-small` | OpenAI 第三代嵌入模型，1536 维 |
| 维度 | 1536 | 向量空间的维度，决定存储和计算开销 |
| 距离度量 | COSINE | Milvus 默认用余弦相似度，范围 [-1, 1] |
| 索引类型 | IVF_FLAT 或 HNSW | HNSW 查询快但构建慢，IVF_FLAT 均衡 |

**Milvus 集合设计：**

```python
# 集合 Schema
fields = [
    FieldSchema(name="id", dtype=DataType.INT64, is_primary=True, auto_id=True),
    FieldSchema(name="chunk_id", dtype=DataType.VARCHAR, max_length=64),
    FieldSchema(name="doc_id", dtype=DataType.VARCHAR, max_length=64),
    FieldSchema(name="source_file", dtype=DataType.VARCHAR, max_length=256),
    FieldSchema(name="snippet", dtype=DataType.VARCHAR, max_length=4096),
    FieldSchema(name="embedding", dtype=DataType.FLOAT_VECTOR, dim=1536),
    FieldSchema(name="department", dtype=DataType.VARCHAR, max_length=64),
    FieldSchema(name="visibility_scope", dtype=DataType.VARCHAR, max_length=16),
]
```

用 OpenAI 的 `text-embedding-3-small` 把查询转成 1536 维向量，在 Milvus 里找最相似的文档块。

**Sparse 检索（BM25 词法匹配）：**

```python
from rank_bm25 import BM25Okapi

# 1. 构建语料库（所有文档块的文本）
corpus = [chunk["snippet"] for chunk in all_chunks]
tokenized_corpus = [jieba.lcut(doc) for doc in corpus]  # 中文用 jieba 分词

# 2. 初始化 BM25
bm25 = BM25Okapi(tokenized_corpus, k1=1.5, b=0.75)

# 3. 查询时打分
tokenized_query = jieba.lcut("年假怎么休")
scores = bm25.get_scores(tokenized_query)  # 返回每个文档的 BM25 分数
```

**BM25 参数调优：**

| 参数 | 默认值 | 作用 | 调大效果 | 调小效果 |
|---|---|---|---|---|
| `k1` | 1.5 | 控制词频饱和度 | 高分词获得更多权重 | 词频影响减弱 |
| `b` | 0.75 | 控制文档长度归一化 | 长文档更吃亏 | 长度影响减弱 |

**为什么不用 Milvus 原生 sparse：**
- `pymilvus` 2.6+ 支持 sparse vector，但 `langchain-milvus` 0.3.3 的 hybrid search API 不完整。
- 首版用本地 `rank_bm25` 实现，保留统一接口，后续可切 Milvus native sparse。

基于词频的文本匹配，适合精确关键词查询。

**为什么两个都要：**
- Dense：擅长语义匹配（"年假怎么休"→"员工年假管理制度"）
- Sparse：擅长精确匹配（"2024 年差旅报销标准"）

### 7.4 RRF 融合

**RRF（Reciprocal Rank Fusion，倒数排名融合）：**

把 Dense 和 Sparse 的结果合并成一个列表。公式：

```
RRF_score = 1 / (k + rank)
```

其中 `k=60`（`knowledge_rrf_rank_constant`），`rank` 是排名位置。

**为什么用 RRF：** 不同检索方法的分数尺度不同（向量相似度 0-1，BM25 几千），不能直接相加。RRF 把排名转成统一分数再融合。

**公式推导：**

```
RRF_score(doc) = Σ 1 / (k + rank_i)

其中：
- k = 60（平滑常数，防止排名第一的文档分数过高）
- rank_i = 文档在第 i 个检索结果中的排名（从 1 开始）
- Σ = 对所有检索方法求和

示例：
文档 A：dense 排第 2，sparse 排第 5
RRF_score(A) = 1/(60+2) + 1/(60+5) = 0.0161 + 0.0154 = 0.0315

文档 B：dense 排第 1，sparse 没出现
RRF_score(B) = 1/(60+1) + 0 = 0.0164

文档 C：dense 没出现，sparse 排第 1
RRF_score(C) = 0 + 1/(60+1) = 0.0164
```

**参数敏感性：**

| k 值 | 效果 | 适用场景 |
|---|---|---|
| k=0 | 排名第一的文档获得极高权重，容易垄断 | 不推荐 |
| k=60 | 平衡，高排名和低排名差距适中 | **论文推荐值，默认用** |
| k=100 | 排名差距更小，融合更平滑 | 检索方法质量差异大时用 |

**去重：** 按 `chunk_id` 去重，同一个文档块在 dense 和 sparse 里都出现时，保留 RRF 分数更高的那个。

### 7.5 重排序（Rerank）

**为什么需要 rerank：** 融合后的结果可能顺序不够好，rerank 用更精细的模型重新打分排序。

**这个项目里的 rerank：** 由于暂时没有 cross-encoder 模型，用的是基于 dense score 的近似 rerank。预留了接口，后续可以替换为 `sentence-transformers` 的 cross-encoder。

**配置参数：**
- `knowledge_rerank_top_k = 5`：rerank 后保留前 5 条
- `knowledge_rerank_input_max = 50`：最多处理 50 条候选
- `knowledge_rerank_input_high_recall_max = 80`：高召回模式下最多 80 条

### 7.6 引用构建（Citation Builder）

**为什么需要引用：** 让用户知道答案来自哪份文档的哪个部分，可以溯源验证。

**CitationItem 结构：**

```python
class CitationItem(BaseModel):
    doc_id: str           # 文档 ID
    source_file: str      # 文件名
    snippet: str          # 文本片段
    section_path: str     # 章节路径（如"第一章 总则"）
    chunk_id: str         # 切块 ID
```

**上下文块构建：**

```python
def _build_context_chunks(candidates: list[dict[str, Any]]) -> list[str]:
    chunks = []
    for i, c in enumerate(candidates, start=1):
        src = str(c.get("source_file", ""))
        sec = str(c.get("section_path", ""))
        ref = f"[{src} {sec}]" if sec else f"[{src} · 第{i}片段}]"
        content = str(c.get("content", c.get("snippet", "")))
        chunks.append(f"{ref} {content}")
    return chunks
```

生成最终答案时，LLM 看到的格式：

```
[员工手册 第一章 总则] 本公司实行标准工时制...
[员工手册 第三章 休假] 员工每年享有带薪年假...
```

### 7.7 Fallback 链路

**什么时候触发 fallback：**
1. 召回不足：检索结果少于 5 条
2. 置信度不足：高置信结果少于 3 条

**Fallback 顺序：**

```
1. Query Rewrite Retry（改写后重试检索）
   ↓ 仍然不足
2. Upscale（换更强的 embedding 模型重试，自动回退）
   ↓ 仍然不足
3. HyDE（生成假设答案再检索，仅限白名单场景）
   ↓ 仍然不足
4. Conservative Answer（返回保守回答"根据现有资料无法确定"）
```

### 7.8 ACL 权限过滤

**VisibilityScope（可见范围）：**

```python
class VisibilityScope(str, Enum):
    PUBLIC = "public"           # 所有人可见
    DEPARTMENT = "department"   # 同部门可见
    PRIVATE = "private"         # 仅上传者可见
    PROJECT = "project"         # 同项目可见（暂未启用）
```

**过滤逻辑：**

```python
def build_acl_filter(user: CurrentUser) -> str:
    conditions = [
        f'visibility_scope == "public"',
        f'(visibility_scope == "department" and department == "{user.department}")',
        f'(visibility_scope == "private" and owner_id == "{user.user_id}")',
    ]
    return " or ".join(conditions)
```

**坑：** `project` scope 需要 `project_ids` 字段，当前用户模型里没有，所以暂时降级为"不启用"。

---

## 八、各模块详细设计

### 8.1 `models`：数据模型

**Pydantic 模型分类：**

| 文件 | 模型类型 | 例子 |
|---|---|---|
| `domain.py` | 领域模型 | `IntentClassification`、`GraphBlueprint` |
| `auth.py` | 认证模型 | `TokenPayload`、`CurrentUser` |
| `knowledge.py` | 知识库模型 | `DocumentMetadata`、`ChunkMetadata` |
| `knowledge_retrieval.py` | RAG 检索模型 | `CitationItem`、`RetrievalDebugTrace`、`KnowledgeAnswerPayload` |
| `artifacts.py` | 前端卡片 | `WeatherArtifact`、`DateArtifact` |
| `chat.py` | 对话模型 | `ChatMessage`、`ChatSession` |

**`KnowledgeAnswerPayload`（新 RAG 链路返回结构）：**

```python
class KnowledgeAnswerPayload(BaseModel):
    answer: str                           # 生成的答案文本
    citations: list[CitationItem]        # 结构化引用（新格式）
    retrieval_debug: RetrievalDebugTrace # 检索调试信息
```

兼容旧格式：同时保留 `draft_answer`、`sources`、`retrieved_docs` 字段。

### 8.2 `chains`：语言链

**Chain = PromptTemplate | LLM | OutputParser**

| 文件 | 作用 | 关键技术 |
|---|---|---|
| `intent_chain.py` | 意图分类 | Few-shot prompt + `PydanticOutputParser` + utility 模型 |
| `rag_chain.py` | RAG 检索 | `run_retrieval_pipeline()` 新链路 / `run_rag_chain()` 旧兼容 |
| `grading_chain.py` | 检索评估 | LLM 判断检索结果是否足够回答用户问题 |
| `planner_chain.py` | 写作规划 | 长文生成前先出大纲，再分段生成 |
| `response_chain.py` | 最终答案生成 | 整合所有上下文，流式输出 |

**`intent_chain.py` 的完整 prompt 模板：**

```python
FEW_SHOTS = """
用户：帮我查一下公司的差旅制度
输出：{"intent":"knowledge","confidence":0.93,...}

用户：请查我的本月薪酬
输出：{"intent":"salary","confidence":0.95,...}
"""

prompt = ChatPromptTemplate.from_messages([
    ("system", "你是企业智能办公助手的意图分类器。..."),
    ("human", "示例：\n{few_shots}\n\n格式要求：\n{format_instructions}\n\n用户问题：{query}"),
])

parser = PydanticOutputParser(pydantic_object=IntentClassification)
chain = prompt | llm | parser
```

**`grading_chain.py` 的 prompt 模板：**

```python
grading_prompt = ChatPromptTemplate.from_messages([
    ("system", "你是一位检索质量评估专家。请判断以下检索结果是否足够回答用户问题。"),
    ("human", "用户问题：{query}\n\n检索到的文档：\n{documents}\n\n请判断：1. 是否足够回答？2. 为什么？"),
])
```

**`response_chain.py` 的 prompt 模板：**

```python
response_prompt = ChatPromptTemplate.from_messages([
    ("system", "你是企业智能办公助手。请根据以下参考资料回答用户问题。"\n"如果资料不足以回答，请明确告知。"\n"回答时请引用资料来源。"),
    ("human", "用户问题：{query}\n\n参考资料：\n{context}\n\n请回答："),
])
```

**`intent_chain.py` 的三层防御：**

```python
async def classify_intent(query: str) -> IntentClassification:
    # 第一层：本地关键词 fast-path（~0ms）
    local_result = _classify_by_local_keywords(query)
    if local_result: return local_result
    
    # 第二层：短查询兜底（"在吗"→chitchat）
    short_fallback = _short_query_chitchat_fallback(query)
    if short_fallback: return short_fallback
    
    # 第三层：utility LLM 分类（~1-2s）
    chain = prompt | llm | parser
    result = await asyncio.wait_for(chain.ainvoke(...), timeout=1.5)
```

**为什么分三层：** 80% 的常见请求走第一层本地规则就搞定了，不用等 LLM。只有模糊的请求才走第三层。

### 8.3 `nodes`：工作流节点

**节点 = 纯函数，输入 state，输出新 state**

**节点异常处理策略：**

```python
# 模式 1：内部捕获，返回降级结果
async def web_search_node(state: dict) -> dict:
    try:
        result = await search_service.search(query)
    except TimeoutError:
        return {"structured_data": {"web_search_failed": True, "message": "搜索超时"}}
    except Exception:
        return {"structured_data": {"web_search_failed": True, "message": "搜索不可用"}}

# 模式 2：抛出异常，由外层统一处理
async def knowledge_rag_node(state: dict) -> dict:
    payload = await run_retrieval_pipeline(query, user=user)
    # 如果 pipeline 内部报错，直接抛出，LangGraph 不会自动 catch
    # 需要在 api/routes 层用 try/except 包裹 graph.invoke()
```

**超时配置：**

| 节点 | 超时 | 配置项 |
|---|---|---|
| 意图分类 | 1.5 秒 | `UTILITY_CLASSIFIER_TIMEOUT_SECONDS` |
| 知识库检索 | 8 秒 | `BOCHA_TIMEOUT_SECONDS`（联网搜索） |
| 答案生成 | 60 秒 | LLM 模型层面 timeout |
| 整体对话 | 120 秒 | FastAPI 路由层 timeout |

| 文件 | 职责 | 输入 | 输出 |
|---|---|---|---|
| `intent_router_node.py` | 识别用户意图 | `query` | `intent`、`confidence`、`candidate_intents` |
| `knowledge_rag_node.py` | 知识库检索 | `query`、`user` | `retrieved_docs`、`draft_answer`、`sources`、`citations` |
| `grader_node.py` | 评估检索质量 | `query`、`sources`/`citations` | `relevant`、`retrieval_score` |
| `web_search_node.py` | 联网搜索 | `query`、`client_ip` | `structured_data`、`sources`、`artifacts` |
| `auth_check_node.py` | 权限校验 | `intent`、`current_user` | `permission_allowed`、`deny_message` |
| `salary_query_node.py` | 查薪酬 | `target_user_id` | `structured_data` |
| `personal_info_node.py` | 查个人信息 | `target_user_id` | `structured_data` |
| `travel_booking_node.py` | 商旅预订 | `query` | `travel_info`、`structured_data` |
| `planner_node.py` | 写作规划 | `query`、`intent` | `outline` |
| `generate_node.py` | 生成答案 | 所有上下文 | `final_answer`、`artifacts` |
| `hallucination_check_node.py` | 幻觉检查 | `final_answer`、`sources` | `grounded` |

**`generate_node.py` 的多层 fallback：**

```python
async def generate_node(state: dict, runtime) -> dict:
    # 1. 权限拒绝 → 直接返回拒绝理由
    if state.get("deny_message"): ...
    
    # 2. 意图澄清 → 直接反问用户
    if state.get("intent") == "clarify": ...
    
    # 3. 固定高频问答 → 直接返回预设答案
    fixed_answer = _fixed_chitchat_answer(...)
    if fixed_answer: ...
    
    # 4. 结构化业务结果 → 直接拼接文本
    structured_answer = _structured_direct_answer(...)
    if structured_answer: ...
    
    # 5. 最后才走 LLM 生成
    final_answer = await stream_final_answer(...)
```

为什么分层？避免所有请求都进 LLM，减少 token 消耗和延迟。

### 8.4 `services`：业务服务

**服务 = 有状态或需要初始化的对象，通过工厂函数获取**

| 服务 | 职责 |
|---|---|
| `knowledge_service.py` | 知识库 CRUD、索引重建 |
| `knowledge_ingestion_service.py` | 文档上传、解析、切块、入库 |
| `query_rewrite_service.py` | 查询改写、关键词提取 |
| `rerank_service.py` | 检索结果重排序 |
| `retrieval_debug_service.py` | 构建检索调试追踪 |
| `retrieval_audit_service.py` | 权限审计日志、敏感查询脱敏 |
| `auth_service.py` | 登录认证、token 管理 |
| `business_db_service.py` | 业务数据库查询封装 |
| `chat_service.py` | 对话历史管理 |
| `weather_extractor.py` | 从搜索结果抽取结构化天气数据 |
| `web_search_service.py` | Bocha API 搜索封装 |
| `travel_service.py` | 商旅 API 调用 |

**单例模式（工厂函数 + 缓存）：**

```python
@lru_cache
def get_knowledge_service():
    return KnowledgeService()
```

所有服务都通过 `get_xxx_service()` 获取，第一次创建，之后复用。

### 8.5 `tools`：工具函数

**Tool = 供 LangChain Agent 调用的函数**

| 文件 | 功能 |
|---|---|
| `postgres_tool.py` | 查询 PostgreSQL 业务数据库 |
| `personal_info_tool.py` | 查询员工个人信息 |
| `travel_api_tool.py` | 调用商旅预订 API |

### 8.6 `vectorstore`：向量存储

**`milvus_client.py`：**

封装 `pymilvus` 的连接、集合创建、向量插入、相似度搜索。

```python
from pymilvus import MilvusClient

client = MilvusClient(uri="http://localhost:19530")
client.search(
    collection_name="enterprise_knowledge",
    data=[[...embedding...]],
    limit=5,
    output_fields=["doc_id", "source_file", "snippet"],
)
```

**坑：** pymilvus 2.6+ 支持稀疏向量，但 `langchain-milvus` 0.3.3 的 hybrid search API 可能不完整，所以 sparse 检索走本地 BM25 实现。

### 8.7 `api/routes`：接口路由

| 文件 | 接口 | 功能 |
|---|---|---|
| `chat.py` | POST /api/chat | 主对话接口，SSE 流式返回 |
| `auth.py` | POST /api/auth/login | 登录，返回 JWT |
| | POST /api/auth/refresh | 刷新 token |
| `knowledge.py` | POST /api/knowledge/upload | 上传文档 |
| | POST /api/knowledge/search | 知识库搜索（新 RAG 链路） |
| | GET /api/knowledge/documents | 文档列表 |

**SSE 路由示例：**

```python
@router.post("/chat")
async def chat(request: ChatRequest, current_user: CurrentUser = Depends(get_current_user)):
    streamer = SSEStreamer()
    graph = get_office_assistant_graph()
    
    # 异步执行 LangGraph
    asyncio.create_task(_run_graph(graph, request, streamer, current_user))
    
    # 返回 SSE 流
    return StreamingResponse(streamer.iter_sse(), media_type="text/event-stream")
```

**关键技术点：**
- `asyncio.create_task()`：在后台运行 LangGraph，不阻塞 SSE 返回。
- `StreamingResponse`：FastAPI 的流式响应类，底层用 `starlette.streaming`。

---

## 九、如何跑通（从零启动）

### 9.1 环境准备

**系统要求：**
- Python 3.11+
- Milvus 向量数据库（本地用 Docker 启动）
- Redis（可选，本地开发可以不开）

**安装 Python 依赖：**

```bash
cd backend
pip install -r requirements.txt
```

**启动 Milvus（Docker）：**

```bash
docker run -d --name milvus -p 19530:19530 -p 9091:9091 \
  milvusdb/milvus:latest
```

**Docker Compose 完整配置（生产环境）：**

```yaml
# docker-compose.yml
version: "3.8"

services:
  app:
    build: .
    ports:
      - "8000:8000"
    environment:
      - APP_PORT=8000
      - MILVUS_HOST=milvus
      - POSTGRES_HOST=postgres
      - REDIS_HOST=redis
    depends_on:
      - milvus
      - postgres
      - redis
    volumes:
      - ./backend/data:/app/data

  milvus:
    image: milvusdb/milvus:latest
    ports:
      - "19530:19530"
    volumes:
      - milvus_data:/var/lib/milvus

  postgres:
    image: postgres:16
    environment:
      POSTGRES_DB: ruirui
      POSTGRES_USER: ruirui
      POSTGRES_PASSWORD: ruirui
    ports:
      - "5432:5432"
    volumes:
      - postgres_data:/var/lib/postgresql/data

  redis:
    image: redis:7-alpine
    ports:
      - "6379:6379"

volumes:
  milvus_data:
  postgres_data:
```

**一键启动脚本：**

```bash
#!/bin/bash
# start.sh
set -e

echo "启动依赖服务..."
docker-compose up -d milvus postgres redis

echo "等待 Milvus 就绪..."
sleep 10

echo "启动应用..."
cd backend
python main.py
```

### 9.2 配置文件

创建 `backend/.env`：

```bash
# 应用基础
APP_NAME=企业智能办公助手
APP_PORT=8000
APP_TIMEZONE=Asia/Shanghai

# LLM（二选一，或两个都配）
ANTHROPIC_API_KEY=your-anthropic-key
ANTHROPIC_MODEL=claude-3-5-sonnet-latest
OPENAI_API_KEY=your-openai-key
OPENAI_MODEL=gpt-4o

# Embedding（知识库需要）
OPENAI_EMBEDDING_MODEL=text-embedding-3-small

# 数据库（本地开发可以留空，自动用 SQLite）
# POSTGRES_HOST=localhost
# POSTGRES_PORT=5432

# 向量库
MILVUS_HOST=localhost
MILVUS_PORT=19530

# 联网搜索（可选）
# BOCHA_API_KEY=your-bocha-key
```

### 9.3 启动服务

```bash
cd backend
python main.py
```

或：

```bash
cd backend
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### 9.4 验证

**检查接口文档：**

```bash
curl http://localhost:8000/api/health
```

**测试登录：**

```bash
curl -X POST http://localhost:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"li.wei","password":"RuiRui123!"}'
```

返回 JWT token。

**测试对话（SSE）：**

```bash
curl -N -X POST http://localhost:8000/api/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"query":"公司年假怎么休","session_id":"test-001"}'
```

**测试知识库搜索：**

```bash
curl -X POST http://localhost:8000/api/knowledge/search \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"query":"差旅报销标准"}'
```

---

## 十、已知坑与解决方案

### 10.1 数据库层

| 坑 | 现象 | 解决方案 |
|---|---|---|
| **SQLite 并发写入** | 多个请求同时写 SQLite，报 `database is locked` | SQLite 写是串行的，生产环境切 PostgreSQL；或加 `timeout` 参数重试 |
| **PostgreSQL 连接泄漏** | 连接数耗尽，新请求连不上 | 用 `pool_pre_ping=True` 检测死连接；确保 `engine.dispose()` 在 finally 里调用 |
| **SQLAlchemy 2.0 语法差异** | 1.x 的 `Query` API 在 2.0 不能用 | 用 `select()` + `Session.execute()`，或设 `future=True` 开启兼容模式 |

### 10.2 LLM 层

| 坑 | 现象 | 解决方案 |
|---|---|---|
| **LLM 超时** | 调用 OpenAI/Anthropic 卡死 | 设 `timeout` 参数（如 `asyncio.wait_for(..., timeout=8.0)`），超时后 fallback |
| **Anthropic thinking 模式 400 错误** | `temperature` 不为 1 时开 thinking 报错 | 代码里强制 `temperature=1.0`（见 `llm.py` 第99行） |
| **max_tokens 太小导致截断** | 长文生成到一半断了 | `anthropic_output_tokens` 默认设 4096（约 2700 中文字），不够再加大 |
| **utility 模型不可用** | 某些供应商（如 MiniMax Coding Plan）只暴露主模型 | 留空 `*_utility_model` 时自动回退到主模型 |

### 10.3 向量检索层

| 坑 | 现象 | 解决方案 |
|---|---|---|
| **Milvus 连接断开** | 长时间没请求后，第一次搜索报错 | `pymilvus` 没有内置重连，需要在业务层 catch 异常后重建连接 |
| **embedding 模型未配置** | 知识库无法向量化 | `OPENAI_EMBEDDING_MODEL` 留空时，系统降级到本地词法检索 |
| **BM25 没有训练语料** | 第一次启动 sparse 检索结果为空 | 在 `rebuild_index()` 时同时构建 BM25 索引 |
| **RRF 参数不当** | 融合后排名不合理 | `knowledge_rrf_rank_constant=60` 是论文推荐值，一般不用改 |

### 10.4 流式输出层

| 坑 | 现象 | 解决方案 |
|---|---|---|
| **SSE 连接中断** | 前端收不到后续消息 | 确保 `push_done()` 后 `push(None)`，`iter_sse()` 遇到 `None` 正确退出 |
| **前端 spinner 卡死** | 节点抛异常后前端一直转圈 | `_with_status` 的 `finally` 里一定 `push_status(..., state="done")` |
| **JSON 中文乱码** | SSE 里中文显示为 \uXXXX | `json.dumps(..., ensure_ascii=False)` |

### 10.5 部署层

| 坑 | 现象 | 解决方案 |
|---|---|---|
| **JWT 密钥泄露** | 用默认密钥部署，被伪造 token | 生产环境必须改 `jwt_secret_key` 和 `jwt_refresh_secret_key` 为随机长字符串 |
| **.env 文件提交到 git** | 密钥泄露 | `.env` 已加入 `.gitignore`，不要手动添加 |
| **Milvus 没启动** | 知识库搜索报错 | 启动脚本里加 Milvus 健康检查，或降级到纯 BM25 |
| **CORS 配置不当** | 前端跨域请求被拦截 | `cors_origins` 里加前端实际域名，不要用 `*` |

---

## 十一、20 个 commit 拆分

如果要从零实现这套后端，建议按这个顺序提交。每个 commit 独立可运行，方便回滚和 review。

| # | Commit 标题（20字左右） | 内容 |
|---|------------------------|------|
| 1 | 初始化 FastAPI 项目与依赖配置 | 创建目录结构，`requirements.txt`，`main.py` 入口 |
| 2 | 搭建 Pydantic 配置中心与环境管理 | `config.py` + `SettingsConfigDict` + `.env` 读取 |
| 3 | 实现异步数据库连接与 SQLAlchemy | `database.py` + SQLite/PostgreSQL 双后端 |
| 4 | 封装 Redis 缓存与会话管理 | Redis 连接封装（如需要） |
| 5 | 接入 Milvus 向量数据库客户端 | `milvus_client.py` + 集合创建/搜索 |
| 6 | 构建 LLM 多供应商抽象层 | `llm.py` + `get_chat_model()` + `get_utility_chat_model()` |
| 7 | 实现 JWT 认证与安全中间件 | `security.py` + `middleware.py` + 全局异常处理 |
| 8 | 设计 SSE 流式输出协议 | `streaming.py` + `SSEStreamer` + 事件类型定义 |
| 9 | 定义 Pydantic 数据模型与领域对象 | `models/*.py` + `IntentClassification` + `GraphState` |
| 10 | 实现意图识别链与三层路由策略 | `intent_chain.py` + 关键词 fast-path + LLM fallback |
| 11 | 构建知识库文档解析与智能切分 | `ingestion/` + `unstructured` 解析 + tiktoken 计数切块 |
| 12 | 实现混合检索与 RRF 排名融合 | `hybrid_retriever.py` + dense(Milvus) + sparse(BM25) + RRF |
| 13 | 搭建重排序与查询改写服务 | `rerank_service.py` + `query_rewrite_service.py` |
| 14 | 构建 ACL 权限与访问策略服务 | `access_policy_service.py` + `VisibilityScope` 过滤 |
| 15 | 实现引用生成与答案构建链 | `citation_builder.py` + `response_chain.py` + 上下文拼接 |
| 16 | 接入联网搜索与天气抽取服务 | `web_search_service.py` + `weather_extractor.py` + Bocha API |
| 17 | 构建审计日志与调试追踪服务 | `retrieval_audit_service.py` + `retrieval_debug_service.py` |
| 18 | 实现薪酬商旅个人信息业务节点 | `salary_query_node.py` + `personal_info_node.py` + `travel_booking_node.py` |
| 19 | 编排 LangGraph 办公助手工作流 | `office_assistant_graph.py` + 条件路由 + 状态管理 |
| 20 | 暴露 RESTful API 路由与集成测试 | `api/routes/*.py` + `pytest` 测试用例 |

**依赖关系图：**

```
commit 1-2: 项目骨架 + 配置中心（所有后续都依赖）
    ↓
commit 3-5: 数据库层（SQLite/PostgreSQL + Milvus + Redis）
    ↓
commit 6-8: 核心服务（LLM + 安全 + 流式）
    ↓
commit 9: 数据模型
    ↓
commit 10-15: AI 核心（意图 + RAG 检索 + 改写 + 重排 + 引用）
    ↓
commit 16-17: 外部服务（搜索 + 审计）
    ↓
commit 18: 业务节点
    ↓
commit 19: 工作流编排
    ↓
commit 20: API 接口 + 测试
```

---

**文档结束。**

如有具体模块想深入了解，或想补充某个部分，继续往下看对应源码文件即可。
