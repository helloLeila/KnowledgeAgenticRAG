"""配置对象测试。

这些测试验证两件事：
1. 没有 backend/.env 时，项目也能用合理默认值启动；
2. 有 backend/.env 时，它要比外层 shell 环境变量更优先，避免本地开发混乱。
"""

import os
from app.core.config import BACKEND_ROOT, Settings
from pathlib import Path

import pytest


def test_settings_use_expected_defaults(monkeypatch) -> None:
    """默认配置应该匹配本地开发环境约定。"""
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_EMBEDDING_MODEL", raising=False)
    settings = Settings(_env_file=None)

    assert settings.app_name == "企业智能办公助手"
    assert settings.api_prefix == "/api"
    assert settings.frontend_url == "http://localhost:5173"
    assert settings.openai_base_url == ""
    assert settings.openai_embedding_model == "text-embedding-3-small"


def test_backend_env_file_path_is_fixed() -> None:
    """后端正式配置源应该固定在 backend/.env。"""
    assert Path(Settings.model_config["env_file"]) == BACKEND_ROOT / ".env"


def test_dotenv_should_override_outer_shell_env(tmp_path, monkeypatch) -> None:
    """backend/.env 应该覆盖外层 shell 里残留的同名变量。"""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OPENAI_BASE_URL=https://file.example.com/v1\n"
        "OPENAI_MODEL=from-file-model\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_BASE_URL", "https://shell.example.com/v1")
    monkeypatch.setenv("OPENAI_MODEL", "from-shell-model")

    settings = Settings(_env_file=env_file)

    assert settings.openai_base_url == "https://file.example.com/v1"
    assert settings.openai_model == "from-file-model"


def test_langsmith_settings_export_current_and_legacy_environment_names(monkeypatch) -> None:
    settings = Settings(
        _env_file=None,
        langsmith_tracing_v2=True,
        langsmith_api_key="test-langsmith-key",
        langsmith_project="test-project",
        langsmith_endpoint="https://eu.api.smith.langchain.com",
    )

    settings.apply_runtime_env()

    assert os.environ["LANGSMITH_TRACING"] == "true"
    assert os.environ["LANGSMITH_API_KEY"] == "test-langsmith-key"
    assert os.environ["LANGSMITH_PROJECT"] == "test-project"
    assert os.environ["LANGSMITH_ENDPOINT"] == "https://eu.api.smith.langchain.com"
    assert os.environ["LANGCHAIN_TRACING_V2"] == "true"
    assert os.environ["LANGCHAIN_API_KEY"] == "test-langsmith-key"
    assert os.environ["LANGCHAIN_PROJECT"] == "test-project"
    assert os.environ["LANGCHAIN_ENDPOINT"] == "https://eu.api.smith.langchain.com"


def test_langsmith_agent_routing_sets_agent_destination_only(monkeypatch) -> None:
    for name in (
        "LANGSMITH_AGENT_ID",
        "LANGSMITH_AGENT_ENVIRONMENT",
        "LANGSMITH_PROJECT",
        "LANGCHAIN_PROJECT",
        "LANGCHAIN_SESSION",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = Settings(
        _env_file=None,
        langsmith_tracing_v2=True,
        langsmith_api_key="test-key",
        langsmith_project="legacy-project",
        langsmith_endpoint="https://api.smith.langchain.com",
        langsmith_agent_id="tongtong",
        langsmith_agent_environment="local",
    )

    settings.apply_runtime_env()

    assert os.environ["LANGSMITH_AGENT_ID"] == "tongtong"
    assert os.environ["LANGSMITH_AGENT_ENVIRONMENT"] == "local"
    assert os.environ["LANGSMITH_ENDPOINT"] == "https://api.smith.langchain.com"
    assert os.environ["LANGCHAIN_ENDPOINT"] == "https://api.smith.langchain.com"
    assert os.environ["LANGSMITH_TRACING"] == "true"
    assert os.environ["LANGCHAIN_TRACING_V2"] == "true"
    assert os.environ["LANGSMITH_API_KEY"] == "test-key"
    assert os.environ["LANGCHAIN_API_KEY"] == "test-key"
    assert "LANGSMITH_PROJECT" not in os.environ
    assert "LANGCHAIN_PROJECT" not in os.environ
    assert "LANGCHAIN_SESSION" not in os.environ


def test_langsmith_project_routing_clears_stale_agent_destination(monkeypatch) -> None:
    monkeypatch.setenv("LANGSMITH_AGENT_ID", "stale-agent")
    monkeypatch.setenv("LANGSMITH_AGENT_ENVIRONMENT", "stale-environment")
    monkeypatch.setenv("LANGCHAIN_SESSION", "existing-session")

    Settings(
        _env_file=None,
        langsmith_project="legacy-project",
        langsmith_agent_id="",
        langsmith_agent_environment="",
    ).apply_runtime_env()

    assert "LANGSMITH_AGENT_ID" not in os.environ
    assert "LANGSMITH_AGENT_ENVIRONMENT" not in os.environ
    assert os.environ["LANGSMITH_PROJECT"] == "legacy-project"
    assert os.environ["LANGCHAIN_PROJECT"] == "legacy-project"
    assert os.environ["LANGCHAIN_SESSION"] == "existing-session"


@pytest.mark.parametrize(
    ("langsmith_agent_id", "langsmith_agent_environment"),
    [("tongtong", ""), ("", "local")],
)
def test_langsmith_agent_destination_requires_id_and_environment_together(
    langsmith_agent_id: str,
    langsmith_agent_environment: str,
    monkeypatch,
) -> None:
    monkeypatch.delenv("LANGSMITH_AGENT_ID", raising=False)
    monkeypatch.delenv("LANGSMITH_AGENT_ENVIRONMENT", raising=False)

    settings = Settings(
        _env_file=None,
        langsmith_agent_id=langsmith_agent_id,
        langsmith_agent_environment=langsmith_agent_environment,
    )

    with pytest.raises(
        ValueError, match="Agent ID and environment must be set together"
    ):
        settings.apply_runtime_env()


def test_langsmith_disabled_setting_overrides_inherited_tracing(monkeypatch) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")

    Settings(_env_file=None, langsmith_tracing_v2=False).apply_runtime_env()

    assert os.environ["LANGSMITH_TRACING"] == "false"
    assert os.environ["LANGCHAIN_TRACING_V2"] == "false"
