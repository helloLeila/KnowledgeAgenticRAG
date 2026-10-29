# 安装后端依赖
backend-install:
	python3 -m pip install -r requirements.txt

# 启动后端开发服务（直接用 venv 里的 uvicorn，无需手动 source 激活）
# 后端正式配置统一放在 backend/.env；这里顺手清掉常见代理变量，避免国内兼容网关误走代理。
dev-backend:
	@unset ALL_PROXY HTTP_PROXY HTTPS_PROXY all_proxy http_proxy https_proxy; \
	NO_PROXY="api.deepseek.com,.deepseek.com,api.minimaxi.com,.minimaxi.com,dashscope.aliyuncs.com,localhost,127.0.0.1" \
	.venv/bin/uvicorn app.main:app --reload --app-dir backend --host 127.0.0.1 --port 8321

# 强杀占用 8000 端口的后端进程（撞到 Address already in use 时使用）
kill-backend:
	@lsof -nP -iTCP:8000 -t | xargs -r kill -9 2>/dev/null || true
	@pkill -9 -f 'uvicorn app.main:app' 2>/dev/null || true
	@echo "8000 端口已释放"

# 运行后端测试总集
test-backend:
	PYTHONPATH=backend .venv/bin/pytest backend/tests -q

# 兼容旧入口，默认等同于后端全量测试
test: test-backend

# 常用后端短命令，适合单文件/单模块快速回归
test-weather:
	PYTHONPATH=backend .venv/bin/pytest backend/tests/test_weather_extractor.py -q

test-web-search:
	PYTHONPATH=backend .venv/bin/pytest backend/tests/test_web_search_node.py -q

test-generate:
	PYTHONPATH=backend .venv/bin/pytest backend/tests/test_generate_node.py -q

test-chat-stream:
	PYTHONPATH=backend .venv/bin/pytest backend/tests/test_chat_stream_api.py -q

test-history:
	PYTHONPATH=backend .venv/bin/pytest backend/tests/test_history_service.py -q

# 前端单测入口。后面只要改 Vue 卡片或 composable，就跑这个。
test-frontend:
	cd frontend && npm test

# 安装前端依赖
frontend-install:
	cd frontend && npm install

# 启动前端开发服务
dev-frontend:
	cd frontend && npm run dev

# 校验前端构建
build-frontend:
	cd frontend && npm run build

# 启动基础设施
compose-up:
	docker compose up -d

# 查看基础设施状态
compose-ps:
	docker compose ps

# ---------- Milvus 运维 ----------

# 启动 Milvus 三件套（etcd + minio + milvus）
milvus-up:
	docker compose up -d etcd minio milvus

# 停止 Milvus
milvus-down:
	docker compose stop etcd minio milvus

# 重启 Milvus
milvus-restart:
	docker compose restart milvus

# 查看 Milvus 实时日志
milvus-logs:
	docker logs -f ruirui-milvus

# Milvus 全链路健康检查（etcd / minio / milvus / pymilvus）
check-milvus:
	python3 scripts/check_milvus.py

# 快速 ping Milvus，只返回版本号
milvus-ping:
	python3 scripts/milvus_ping.py

# 把本地知识库索引同步到 Milvus。清掉常见代理变量，避免 DashScope embedding 请求误走 SOCKS 代理。
sync-milvus:
	@unset ALL_PROXY HTTP_PROXY HTTPS_PROXY all_proxy http_proxy https_proxy; \
	NO_PROXY="dashscope.aliyuncs.com,.aliyuncs.com,localhost,127.0.0.1" \
	PYTHONPATH=backend .venv/bin/python scripts/sync_local_to_milvus.py
