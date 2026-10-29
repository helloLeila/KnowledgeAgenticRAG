# Milvus 本地开发环境运维手册

> 本文档是一份**从 0 开始的完整配置指南**，记录本项目 Docker Compose 环境下 Milvus 的部署、连接、运维、排查全流程。与《Milvus 深度技术指南》互补——那份讲原理，这份讲实操和生产线最佳实践。

---

## 前置要求

| 依赖 | 版本要求 | 验证命令 |
|------|----------|----------|
| Docker | 20.10+ | `docker --version` |
| Docker Compose | 2.20+ | `docker compose version` |
| Python | 3.11+ | `python3 --version` |
| pymilvus | 2.6.x | `pip show pymilvus` |

**磁盘空间**：Milvus standalone 首次拉取镜像约需 3GB 空间，运行后数据目录 `./volumes/milvus` 视数据量增长，建议预留 10GB+。

---

## 从 0 开始配置

### 步骤 1：确认 docker-compose.yml 已包含 Milvus

本项目的 `docker-compose.yml` 已经内置了 Milvus standalone 部署所需的全部组件，无需额外安装。三件套如下：

| 组件 | 镜像 | 容器名 | 端口 | 作用 |
|------|------|--------|------|------|
| etcd | `quay.io/coreos/etcd:v3.5.25` | `ruirui-milvus-etcd` | 2379 (内部) | 元数据存储 |
| minio | `minio/minio:RELEASE.2024-05-28T17-19-04Z` | `ruirui-milvus-minio` | 9000 / 9001 | 对象存储 |
| Milvus | `milvusdb/milvus:v2.6.15` | `ruirui-milvus` | 19530 / 9091 | 向量数据库引擎 |

### 步骤 2：修复 minio 健康检查（必须做，否则启动失败）

`docker-compose.yml` 中 minio 的 healthcheck 使用了 `curl`，但 minio 官方镜像**没有内置 curl**，导致健康检查永远失败，Milvus 因 `depends_on: condition: service_healthy` 而无法启动。

**修复方式**：将 `docker-compose.yml` 中 minio 的 healthcheck 从 `curl` 改为 `wget`：

```yaml
  minio:
    # ... 其他配置不变 ...
    healthcheck:
      test: ["CMD", "wget", "--no-verbose", "--tries=1", "--spider", "http://localhost:9000/minio/health/live"]
      interval: 30s
      timeout: 20s
      retries: 3
```

> **为什么不改 depends_on？** 保留 `condition: service_healthy` 是生产线最佳实践——确保依赖真正就绪后才启动下游服务，避免启动时序 race condition。

### 步骤 3：安装 pymilvus

```bash
pip install "pymilvus>=2.6.0,<2.7.0"
```

> **版本对齐原则**：Milvus Server (`v2.6.15`) 与 pymilvus (`2.6.x`) 必须大版本对齐。升级 Server 时必须同步升级 SDK，否则会出现序列化错误或 Schema 解析失败。

---

## 启动 Milvus

### 一键启动（推荐）

```bash
make milvus-up
```

等价于：

```bash
docker compose up -d etcd minio milvus
```

首次启动需要拉取三个镜像（etcd ~60MB，minio ~240MB，Milvus ~1.5GB），根据网络情况可能需要 3-10 分钟。拉取完成后，Milvus 内部还需要 15-30 秒初始化 etcd 元数据和 minio bucket。

### 验证启动是否成功

```bash
make check-milvus
```

正常输出示例：

```
Milvus 健康检查
----------------------------------------
  ruirui-milvus            Up 2 minutes (healthy)
  ruirui-milvus-minio      Up 2 minutes (healthy)
  ruirui-milvus-etcd       Up 2 minutes (healthy)
  etcd                     OK
  minio                    OK
  milvus                   OK
  pymilvus                 OK (server 2.6.15)
----------------------------------------
结果: 全部正常
```

如果任何一项显示 `FAIL`，跳到**故障排查**章节。

### 快速连通性测试

```bash
make milvus-ping
# 输出: 2.6.15
```

---

## 项目代码中的连接方式

### 方式一：MilvusClient（推荐，本项目使用）

项目配置在 `backend/app/core/config.py`：

```python
MILVUS_HOST = "localhost"
MILVUS_PORT = 19530
MILVUS_COLLECTION_NAME = "enterprise_knowledge"
```

代码中使用：

```python
from pymilvus import MilvusClient

client = MilvusClient(
    uri="http://localhost:19530",
    token="root:Milvus",  # 默认账号，生产必须改
)

# 检查集合是否存在
if client.has_collection("enterprise_knowledge"):
    client.load_collection("enterprise_knowledge")
    results = client.search(
        collection_name="enterprise_knowledge",
        data=[[0.1] * 768],  # 查询向量
        limit=5,
    )
```

### 方式二：KnowledgeVectorStore（本项目封装）

```python
from backend.app.vectorstore.milvus_client import get_knowledge_vectorstore

store = get_knowledge_vectorstore()
results = store.search(
    query="员工年假制度",
    access_policy=current_user_access_policy,
    top_k=5,
)
```

**关键设计**：`get_knowledge_vectorstore()` 内部实现了**三副本容错**（内存 records + 本地 JSON 文件 + Milvus 向量索引）。即使 Milvus 暂时连不上也不会抛异常，会降级到本地检索，保证服务可用性。

---

## 踩坑记录（生产线真实案例）

### 坑 1：minio 健康检查失败导致 Milvus 无法启动

**现象**：

```bash
$ make milvus-up
[+] Running 0/3
 ⠿ Container ruirui-milvus-minio  Error
dependency failed to start: container ruirui-milvus-minio is unhealthy
```

**根因**：minio 镜像里没有 `curl`，`healthcheck.test` 中的 `curl` 命令执行失败，容器被标记 `unhealthy`。Milvus 的 `depends_on` 配置了 `condition: service_healthy`，所以拒绝启动。

**解决**：按上文**步骤 2**修复 `docker-compose.yml`，将 `curl` 改为 `wget`。

**验证 minio 是否真的正常**（即使健康检查还没通过）：

```bash
docker logs ruirui-milvus-minio | tail -5
# 看到 "Status: 1 Online, 0 Offline" 即表示 minio 服务正常
```

**生产线教训**：使用第三方镜像时，healthcheck 命令必须确认目标镜像内有该工具。minio 官方镜像有 `wget` 但没有 `curl`，`wget --spider` 是更稳妥的选择。

---

### 坑 2：首次启动后立刻连接报错 `UNAVAILABLE`

**现象**：

```
Error: 14 UNAVAILABLE: No connection established
```

**根因**：`docker compose up` 返回后，Milvus 容器虽然处于 `Up` 状态，但内部组件（Proxy、QueryCoord、QueryNode、DataNode 等）还在逐个初始化，gRPC 服务（端口 19530）尚未完全就绪。

**解决**：启动后等待 15-30 秒再连接。或者在代码中实现指数退避重试：

```python
import time
from pymilvus import MilvusClient

for attempt in range(10):
    try:
        client = MilvusClient("http://localhost:19530")
        version = client.get_server_version()
        print(f"连接成功，版本: {version}")
        break
    except Exception:
        wait = min(2 ** attempt, 30)  # 指数退避，最大 30 秒
        print(f"第 {attempt + 1} 次重试，等待 {wait}s...")
        time.sleep(wait)
```

**生产线教训**：容器 `Up` 不等于服务就绪。生产线部署必须做 readiness probe，不能直接依赖容器状态。`docker-compose.yml` 中 Milvus 已配置 `healthcheck` 和 `start_period: 90s`，但在应用代码侧也应实现重试逻辑。

---

### 坑 3：pymilvus SDK 与 Milvus Server 版本不匹配

**现象**：连接成功，但执行 `search()` 或 `load_collection()` 时报：

```
[UnexpectedError] the length of valid_data of field($meta) is wrong
```

或序列化错误、Schema 解析失败。

**根因**：`pymilvus` 和 `milvusdb/milvus` 的版本必须大版本对齐。本项目当前组合：

- Server: `milvusdb/milvus:v2.6.15`
- Client: `pymilvus==2.6.12`

**解决**：升级 Server 时同步升级 SDK：

```bash
pip install --upgrade "pymilvus>=2.6.0,<2.7.0"
```

**特别注意 2.5 → 2.6 的兼容性坑**：Milvus 2.6 早期版本（< 2.6.13）有动态字段兼容性问题，如果 Collection 使用了动态字段（dynamic field），升级后会报 `valid_data` 长度错误。必须升级到 `2.6.13+`。

---

### 坑 4：Load Collection 卡死或超时

**现象**：`client.load_collection("xxx")`  hangs 住 30 秒以上，或返回超时错误。

**排查四步法**：

1. **客户端超时是否够长**：开发环境 `timeout=30s`，生产环境至少 `60s`，大数据量 Collection 可能需要 `120s`。
2. **服务端负载**：`docker stats ruirui-milvus` 查看 CPU/内存是否打满。Milvus standalone 模式建议至少 4GB 内存。
3. **etcd 健康**：`docker logs ruirui-milvus-etcd | tail -20`，确认没有 `raft` 选举异常或磁盘空间不足（`etcd: no space`）。
4. **网络连通性**：三个容器是否在同一个 Docker network 里，`docker network inspect tongtong_default` 查看。

**常见根因**：不是 Collection 数据量大，而是 etcd schema 版本未初始化（在 Milvus 日志里搜索 `current schema version 0`）。这通常发生在 etcd 数据被意外清理后。

**解决**：

```bash
make milvus-restart
# 或
docker restart ruirui-milvus
```

如果仍不行，彻底清理 Milvus 数据（注意会丢失向量索引，内存和本地 JSON 副本不受影响）：

```bash
make milvus-down
docker compose rm -f milvus
rm -rf volumes/milvus/*
make milvus-up
```

---

### 坑 5：Dimension mismatch（维度不匹配）

**现象**：插入数据或搜索时报：

```
Dimension mismatch, expected 768, got 384
```

**根因**：Collection 创建时 `dim=768`，但实际传入的向量维度是 384（换了 embedding 模型）。

**关键事实**：Milvus 的 `dim` **一旦创建不可更改**。没有 `ALTER COLLECTION SET dim = xxx` 这种操作。

**解决**：

- 如果新模型支持 Matryoshka（如 OpenAI `text-embedding-3` 系列），可以在 embedding 阶段截断到原维度。
- 如果不支持，只能**删除并重建 Collection**，然后重新灌入数据。

**本项目防御措施**：`backend/app/services/knowledge_ingestion_service.py` 中的 `ChunkingStrategyResolver` 在切分阶段就固定了 embedding 维度，入库前会做维度校验，避免写入维度不一致的数据。

---

## 日常运维命令速查

本项目通过 **Makefile** 封装了所有常用命令，避免手写冗长的 docker 命令。

```bash
# 启动 Milvus 三件套
make milvus-up

# 停止 Milvus（保留数据）
make milvus-down

# 重启 Milvus
make milvus-restart

# 查看 Milvus 实时日志
make milvus-logs

# 全链路健康检查（etcd / minio / milvus / pymilvus）
make check-milvus

# 快速 ping，只返回版本号
make milvus-ping

# 查看所有基础设施状态
make compose-ps
```

**底层等价命令**（Makefile 封装的内容）：

```bash
# 启动
docker compose up -d etcd minio milvus

# 停止
docker compose stop etcd minio milvus

# 重启
docker compose restart milvus

# 日志
docker logs -f ruirui-milvus

# 健康检查
python3 scripts/check_milvus.py

# 快速 ping
python3 scripts/milvus_ping.py
```

### 数据清理（谨慎操作）

```bash
# 彻底清理（删容器 + 删数据，向量索引全部丢失！）
make milvus-down
docker compose rm -f etcd minio milvus
rm -rf volumes/milvus volumes/minio volumes/etcd

# 只删 Milvus 数据（etcd/minio 保留）
make milvus-down
docker compose rm -f milvus
rm -rf volumes/milvus/*
make milvus-up
```

> **重要**：Milvus 是本项目的**第三副本**（内存 records → 本地 JSON → Milvus 向量索引）。清理 Milvus 数据不会丢失业务数据，因为内存 records 和本地 JSON 文件仍然保留，Milvus 可以在下次启动后从 JSON 文件重新构建索引。

---

## 故障排查速查表

| 现象 | 先查什么 | 常见原因 | 解决 |
|------|----------|----------|------|
| `UNAVAILABLE: No connection established` | `make check-milvus` | Milvus 没启动或还在初始化 | `make milvus-up`，等 30 秒 |
| `dependency failed: minio unhealthy` | `docker logs ruirui-milvus-minio` | minio healthcheck 缺少 `curl` | 修复 `docker-compose.yml`，`curl` → `wget` |
| 连接成功但 `search` 报错 | `pip show pymilvus` | SDK 与 Server 版本不匹配 | 对齐两者版本 |
| `load_collection` 超时 | `docker stats` + `docker logs` | 内存不足 / etcd 异常 | 加内存或 `make milvus-restart` |
| `dimension mismatch` | Collection Schema | dim 与实际向量不一致 | 重建 Collection |
| 检索结果为空 | `client.get_load_state()` | 忘记 `load_collection` | 先 load 再 search |
| 权限拒绝 | `db.select_grant` | RBAC 用户权限不足 | 检查 Role-Privilege 绑定 |

---

## 生产线最佳实践总结

1. **版本锁定**：`docker-compose.yml` 中所有镜像必须带明确 tag（如 `v2.6.15`），禁止用 `latest`，避免环境漂移。

2. **健康检查必须可靠**：第三方镜像的 healthcheck 命令要先验证目标镜像是否包含该工具。`wget --spider` 比 `curl -f` 在 minio 镜像中更可靠。

3. **依赖就绪后才启动下游**：`depends_on` + `condition: service_healthy` 防止启动时序 race condition，比单纯的 `depends_on`（只等容器 Up）更安全。

4. **应用侧做重试**：即使 Docker healthcheck 通过，Milvus 内部组件可能还在初始化。应用代码必须实现指数退避重试，不能直接依赖容器状态。

5. **三副本容错**：本项目 `KnowledgeVectorStore` 的内存 + 本地 JSON + Milvus 设计，确保即使 Milvus 完全不可用，检索服务也能降级运行，不会硬中断。

6. **dim 预先设计**：Collection 的 `dim` 不可变更，Schema 设计阶段就要确定 embedding 模型和维度。切换模型时优先考虑 Matryoshka 截断，避免重建 Collection。

7. **Makefile 封装运维命令**：所有日常操作通过 `make` 执行，降低团队成员的学习成本和操作失误概率。

---

## 相关文档与代码

- [Milvus 深度技术指南](2026-05-31-milvus-deep-dive.md) — 原理、架构、索引选型、一致性级别等完整知识
- 官方文档：https://milvus.io/docs
- 本项目 Milvus 封装：`backend/app/vectorstore/milvus_client.py`
- 健康检查脚本：`scripts/check_milvus.py`
- 快速连通脚本：`scripts/milvus_ping.py`
- 项目配置：`backend/app/core/config.py`
