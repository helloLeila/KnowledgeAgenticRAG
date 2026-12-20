"""测试环境统一设置。"""

from __future__ import annotations

import os

import pytest

from app.core.config import get_settings

# 单元测试默认不读取开发者本机的 backend/.env，避免真实 key / 私有配置污染测试结果。
os.environ.setdefault("TONGTONG_TESTING", "1")

TEST_ISOLATED_ENV_KEYS = [
    "LLM_PROVIDER",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_BASE_URL",
    "DEEPSEEK_MODEL",
    "DEEPSEEK_UTILITY_MODEL",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_MODEL",
    "OPENAI_UTILITY_MODEL",
    "OPENAI_EMBEDDING_MODEL",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_UTILITY_MODEL",
    "ANTHROPIC_THINKING_BUDGET",
    "ANTHROPIC_MAX_TOKENS",
    "ANTHROPIC_OUTPUT_TOKENS",
    "TRAVEL_API_BASE_URL",
    "TRAVEL_API_PATH",
    "TRAVEL_API_AUTH_TOKEN",
    "BOCHA_API_KEY",
    "BOCHA_BASE_URL",
]


@pytest.fixture(autouse=True)
def clear_settings_cache(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """每个测试前后都隔离运行时环境与数据文件，保证测试幂等且绝不污染工作区真实数据或因缺失本地 .db 在 CI 失败。"""
    for key in TEST_ISOLATED_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)

    # 将聊天历史、演示 SQLite 库、知识索引目录、上传目录及兼容 metadata 快照全部隔离到每个测试独立的 tmp_path：
    # 1. 防止测试之间通过共享 backend/data/knowledge_index/local_index.json 串扰或弄脏 git 跟踪的 knowledge_metadata.json；
    # 2. 保证在干净 GitHub Actions Ubuntu CI（无本机缓存文件、无 Docker 数据库）下每个用例都拥有确定性的种子数据与索引。
    isolated_history = tmp_path / "test_chat_history.json"
    isolated_db = tmp_path / "test_business_demo.db"
    isolated_index_dir = tmp_path / "knowledge_index"
    isolated_upload_dir = tmp_path / "uploads"
    isolated_metadata = tmp_path / "knowledge_metadata.json"
    monkeypatch.setenv("CHAT_HISTORY_PATH", str(isolated_history))
    monkeypatch.setenv("BUSINESS_DB_PATH", str(isolated_db))
    monkeypatch.setenv("BUSINESS_DB_BACKEND", "sqlite")
    monkeypatch.setenv("KNOWLEDGE_INDEX_DIR", str(isolated_index_dir))
    monkeypatch.setenv("UPLOAD_DIR", str(isolated_upload_dir))
    monkeypatch.setenv("KNOWLEDGE_METADATA_PATH", str(isolated_metadata))

    get_settings.cache_clear()

    from app.core.database import seed_business_database
    from app.services.auth_service import get_auth_service
    from app.services.business_db_service import get_business_database_service
    from app.services.chat_service import get_chat_service
    from app.services.history_service import get_history_service
    from app.services.knowledge_repository import get_knowledge_repository
    from app.services.knowledge_service import get_knowledge_service
    from app.services.retrieval_audit_service import get_retrieval_audit_service
    from app.vectorstore.milvus_client import get_knowledge_vectorstore

    get_business_database_service.cache_clear()
    get_knowledge_repository.cache_clear()
    get_knowledge_vectorstore.cache_clear()
    get_knowledge_service.cache_clear()
    get_retrieval_audit_service.cache_clear()
    get_history_service.cache_clear()
    get_auth_service.cache_clear()
    get_chat_service.cache_clear()
    seed_business_database()
    # seed 完成后必须再次清空 get_settings 缓存，确保测试函数体内调用 monkeypatch.setenv(...) 能重新构造最新 Settings！
    get_settings.cache_clear()

    yield

    get_settings.cache_clear()
    get_business_database_service.cache_clear()
    get_knowledge_repository.cache_clear()
    get_knowledge_vectorstore.cache_clear()
    get_knowledge_service.cache_clear()
    get_retrieval_audit_service.cache_clear()
    get_history_service.cache_clear()
    get_auth_service.cache_clear()
    get_chat_service.cache_clear()
