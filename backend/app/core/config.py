"""应用配置。"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote_plus

from pydantic import Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
BACKEND_ROOT = PROJECT_ROOT / "backend"
DATA_ROOT = BACKEND_ROOT / "data"


class Settings(BaseSettings):
    """项目配置对象。"""

    model_config = SettingsConfigDict(
        # 后端运行时只认 backend/.env 这一个正式配置源。
        # 这样可以和 frontend/.env 清晰分层，避免根目录再出现第三份配置。
        env_file=BACKEND_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """把 backend/.env 提升为本地开发的首选来源。

        背景：
        - 这套项目明确要求前后端配置分离：后端看 backend/.env，前端看 frontend/.env。
        - 真实开发里，外层 shell 常常残留 OPENAI_* / ANTHROPIC_* 变量，
          如果仍让系统环境变量优先，就会出现“明明改了 backend/.env，但程序还是读旧值”的错觉。

        因此这里把 dotenv 放到 env 前面：
        1. 显式传入的初始化参数优先级最高；
        2. backend/.env 作为正式配置源；
        3. shell 环境变量只作为兜底补充；
        4. 最后才是 secrets 文件。
        """
        return (
            init_settings,
            dotenv_settings,
            env_settings,
            file_secret_settings,
        )

    app_name: str = "企业智能办公助手"
    app_version: str = "1.0.0"
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    api_prefix: str = "/api"
    app_timezone: str = "Asia/Shanghai"
    frontend_url: str = "http://localhost:5173"
    public_api_base_url: str = "http://localhost:8000/api"
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ]
    )

    # ===== LLM 提供方配置 =====
    # 可选值：deepseek / openai / anthropic
    # - openai：走 OpenAI 协议（OpenAI 官方 / MiniMax 按量计费 / 任何 OpenAI 兼容网关）
    # - anthropic：走 Anthropic 协议（Claude 官方 / MiniMax Token Plan / Coding Plan 等订阅 key）
    # 留空时按 DeepSeek / Anthropic / OpenAI 的 Key 顺序自动判断。
    llm_provider: str = ""

    # DeepSeek 聊天独立配置；OPENAI_* 可继续用于现有 DashScope Embedding。
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"
    deepseek_utility_model: str = "deepseek-flash"

    # OpenAI / OpenAI 兼容配置（pay-as-you-go 类 key 走这里）
    openai_api_key: str = ""
    openai_base_url: str = ""
    openai_model: str = "gpt-4o"
    # 轻量 utility 模型：用于意图分类 / grading / 字段抽取 / 写作大纲规划等
    # 需要"快+确定"的小链路。详见 docs/agent-design/02-routing-and-model-tiers.md。
    # 留空则回退到 openai_model（但延迟会等同主模型，失去本设计目的）。
    openai_utility_model: str = "gpt-4o-mini"
    # 如果当前供应商没有可用的云端 Embedding 接口，可由 embedding_provider="auto" 自动启用本地多语种 ONNX 向量模型。
    openai_embedding_model: str = "text-embedding-3-small"
    # Embedding 提供方：auto（有云端 Key 优先云端，否则在线环境自动启用本地 FastEmbed ONNX 模型）/ openai / fastembed / none
    embedding_provider: str = "auto"
    # 默认中英双语 384 维本地神经向量模型（同时覆盖中文法规制度与英文财报 PDF，无需外部 API Key）
    local_embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

    # Anthropic / Anthropic 兼容配置（MiniMax Token Plan / Coding Plan 的 sk-cp- key 走这里）
    anthropic_api_key: str = ""
    anthropic_base_url: str = ""
    anthropic_model: str = "claude-3-5-sonnet-latest"
    # 轻量 utility 模型（Anthropic 协议侧）。订阅类网关（MiniMax Token/Coding Plan）
    # 通常只暴露主模型，留空时 get_utility_chat_model() 会回退到 anthropic_model。
    # 部署到 Claude 官方时建议设为 "claude-3-5-haiku-latest"。
    anthropic_utility_model: str = ""
    # 推理模型（Claude 3.7+ extended thinking / MiniMax M2.x）的思考预算 token 数。
    # 0 = 禁用，不让模型走 thinking 通道；>0 = 开启并允许模型最多消耗这么多 token 在内部推理上。
    # 仅对生成最终答案的链路生效，意图分类/抽取等需要确定性输出的小链路始终关闭。
    anthropic_thinking_budget: int = 4000
    # 开启 thinking 时单次响应的最大 token 上限（thinking + 答案 总额度）。
    # 必须严格 > anthropic_thinking_budget，给正式答案留空间。
    anthropic_max_tokens: int = 8192
    # 关闭 thinking 时纯答案的输出预算。中文 ~1.5 字/token，4096 tokens ≈ 2700 字，
    # 留够长文写作场景。如果用户经常要求 5000 字以上长文，把这个值开到 8192。
    # 历史背景：langchain-anthropic 默认 max_tokens=1024（≈ 700 中文字），
    # 经常导致"用户要 1000 字、模型只产 500-700 字"的截断。详见
    # docs/agent-design/03-output-format-and-length.md。
    anthropic_output_tokens: int = 4096

    langsmith_tracing_v2: bool = False
    langsmith_api_key: str = ""
    langsmith_project: str = "ruirui-office-assistant"
    langsmith_endpoint: str = "https://api.smith.langchain.com"
    langsmith_agent_id: str = ""
    langsmith_agent_environment: str = ""

    jwt_secret_key: str = "ruirui-access-secret"
    jwt_refresh_secret_key: str = "ruirui-refresh-secret"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 120
    refresh_token_expire_days: int = 7

    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "ruirui"
    postgres_user: str = "ruirui"
    postgres_password: str = "ruirui"
    business_db_backend: str = "auto"
    postgres_connect_timeout_seconds: int = 2

    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: str = ""

    milvus_host: str = "localhost"
    milvus_port: int = 19530
    milvus_user: str = ""
    milvus_password: str = ""
    milvus_secure: bool = False
    milvus_collection_name: str = "enterprise_knowledge"

    default_department: str = "HR"
    knowledge_top_k: int = 5
    intent_confidence_threshold: float = 0.7
    llm_relevance_threshold: float = 0.6
    max_retry_count: int = 3
    travel_api_base_url: str = ""
    travel_api_path: str = "/orders"
    travel_api_auth_token: str = ""
    travel_api_timeout_seconds: float = 10.0
    travel_api_fallback_enabled: bool = True
    # 商旅高危写操作前是否强制触发 LangGraph interrupt() 人工确认（生产环境强制开启）
    travel_require_approval: bool = False

    # ===== 安全、限流与文件上传边界配置 =====
    # 是否允许在 URL Query 参数中携带 access_token（仅开发调试兼容 EventSource；生产环境强制禁用）
    allow_query_access_token: bool = True
    # 单文件上传最大体积（MB），超出直接拒绝读取，防止大文件打爆容器内存 OOM
    max_upload_size_mb: int = 20
    # 单用户/单 IP 每分钟请求速率上限（0 表示关闭限流）
    rate_limit_rpm: int = 180

    # ===== Rerank 与答案忠实度（Groundedness）校验配置 =====
    # 可选值：auto / dashscope / openai_compatible / lexical_hybrid / none
    rerank_provider: str = "auto"
    rerank_model: str = "gte-rerank-v2"
    rerank_api_url: str = ""
    rerank_api_key: str = ""
    rerank_timeout_seconds: float = 3.0
    rerank_min_score: float = 0.0
    enable_grounding_check: bool = True

    # ===== 企业知识库 RAG 核心配置 =====
    knowledge_chunk_size: int = 512
    knowledge_chunk_overlap: int = 128
    knowledge_rewrite_retry_max: int = 1
    knowledge_rrf_rank_constant: int = 60
    knowledge_rerank_top_k: int = 5
    knowledge_rerank_input_max: int = 50
    knowledge_rerank_input_high_recall_max: int = 80
    knowledge_retrieval_profile: str = "standard"
    knowledge_bias_mode: str = "balanced"
    knowledge_low_recall_threshold: int = 5
    knowledge_low_confidence_threshold: int = 3
    knowledge_history_lookup_enabled: bool = True
    retrieval_debug_trace_retention_days: int = 7
    access_audit_log_retention_days: int = 180
    user_behavior_log_retention_days: int = 30

    # ===== Bocha Web Search 配置 =====
    # 详见 openspec/changes/add-web-research-intent。
    # 留空 BOCHA_API_KEY 时,web_research_write 路径会自动降级到 direct_write,
    # 启动不会报错,适合本地未配置 key 的开发场景。
    bocha_api_key: str = ""
    bocha_base_url: str = "https://api.bocha.cn/v1"
    # 单次返回的搜索结果条数(1-10)。Bocha 默认 10,但前端 chip 渲染压力 + 模型上下文都
    # 不需要那么多,5 条足够覆盖大多数写作素材场景。
    bocha_max_results: int = 5
    # 单次调用超时秒数。Bocha 是出网 HTTP 调用(DNS + TLS + 远端检索),实测 RTT
    # 通常在 2-6s,8s 给慢路径留足余量,超时即降级避免卡死。
    # 历史教训:最初对齐 utility 分类的 1.5s 阈值导致几乎必然超时,详见
    # docs/后端启动手册.md#125-bocha-联网搜索每次都-timeout。
    bocha_timeout_seconds: float = 8.0
    # Bocha freshness 过滤:oneDay / oneWeek / oneMonth / oneYear / noLimit。
    # 默认 oneMonth 兼顾"今天天气""2026 趋势""最新新闻"等多数场景。
    bocha_freshness: str = "oneMonth"

    upload_dir: Path = DATA_ROOT / "uploads"
    knowledge_index_dir: Path = DATA_ROOT / "knowledge_index"
    knowledge_seed_dir: Path = DATA_ROOT / "seed_docs"
    knowledge_metadata_path: Path = DATA_ROOT / "knowledge_metadata.json"
    chat_history_path: Path = DATA_ROOT / "chat_history.json"
    business_db_path: Path = DATA_ROOT / "business_demo.db"

    @property
    def business_database_url(self) -> str:
        """返回供 SQLDatabase 使用的本地数据库地址。"""
        return f"sqlite:///{self.business_db_path}"

    @property
    def postgres_database_url(self) -> str:
        """返回 PostgreSQL 连接地址。"""
        user = quote_plus(self.postgres_user)
        password = quote_plus(self.postgres_password)
        return f"postgresql+psycopg://{user}:{password}@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"

    @property
    def openai_enabled(self) -> bool:
        """是否启用真实 OpenAI 模型。"""
        return bool(self.openai_api_key.strip())

    @property
    def anthropic_enabled(self) -> bool:
        """是否配置了 Anthropic / Anthropic 兼容 key。"""
        return bool(self.anthropic_api_key.strip())

    @property
    def active_llm_provider(self) -> str:
        """选择当前生效的聊天模型提供方。

        优先级：
        1. 如果 LLM_PROVIDER 显式指定为 deepseek / openai / anthropic，则尊重显式配置；
        2. 否则按 DeepSeek、Anthropic、OpenAI 的顺序检查已填写的 Key；
        3. 都没配置则返回 ''，上层据此走 fallback。
        """
        explicit = self.llm_provider.strip().lower()
        if explicit in {"deepseek", "openai", "anthropic"}:
            return explicit
        if self.deepseek_api_key.strip():
            return "deepseek"
        if self.anthropic_enabled:
            return "anthropic"
        if self.openai_enabled:
            return "openai"
        return ""

    @property
    def llm_enabled(self) -> bool:
        """是否至少有一种聊天模型可用。"""
        if self.active_llm_provider == "deepseek":
            return bool(self.deepseek_api_key.strip())
        return self.active_llm_provider != ""

    @property
    def has_embedding_model(self) -> bool:
        """是否配置了可用的 Embedding 模型名。"""
        return bool(self.openai_embedding_model.strip())

    @property
    def bocha_enabled(self) -> bool:
        """是否配置了 Bocha API key。留空时 web_research_write 会降级到 direct_write。"""
        if self.bocha_api_key.strip():
            return True
        if os.getenv("TONGTONG_TESTING") == "1":
            return bool(os.getenv("BOCHA_API_KEY", "").strip())
        return False

    @property
    def normalized_business_db_backend(self) -> str:
        """标准化结构化数据后端类型。"""
        value = self.business_db_backend.strip().lower()
        if value in {"sqlite", "postgres", "auto"}:
            return value
        return "auto"

    def ensure_directories(self) -> None:
        """确保运行目录存在。"""
        DATA_ROOT.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.knowledge_index_dir.mkdir(parents=True, exist_ok=True)
        self.knowledge_seed_dir.mkdir(parents=True, exist_ok=True)

    def apply_runtime_env(self) -> None:
        """把 LangSmith 相关配置同步到运行时环境。"""
        agent_id = self.langsmith_agent_id.strip()
        agent_environment = self.langsmith_agent_environment.strip()
        if bool(agent_id) != bool(agent_environment):
            raise ValueError(
                "LangSmith Agent ID and environment must be set together"
            )

        tracing_enabled = "true" if self.langsmith_tracing_v2 else "false"
        os.environ["LANGSMITH_TRACING"] = tracing_enabled
        os.environ["LANGCHAIN_TRACING_V2"] = tracing_enabled
        if self.langsmith_api_key:
            os.environ["LANGSMITH_API_KEY"] = self.langsmith_api_key
            os.environ["LANGCHAIN_API_KEY"] = self.langsmith_api_key

        if agent_id and agent_environment:
            os.environ["LANGSMITH_AGENT_ID"] = agent_id
            os.environ["LANGSMITH_AGENT_ENVIRONMENT"] = agent_environment
            for name in (
                "LANGSMITH_PROJECT",
                "LANGCHAIN_PROJECT",
                "LANGCHAIN_SESSION",
            ):
                os.environ.pop(name, None)
        else:
            os.environ.pop("LANGSMITH_AGENT_ID", None)
            os.environ.pop("LANGSMITH_AGENT_ENVIRONMENT", None)
            if self.langsmith_project:
                os.environ["LANGSMITH_PROJECT"] = self.langsmith_project
                os.environ["LANGCHAIN_PROJECT"] = self.langsmith_project

        if self.langsmith_endpoint:
            os.environ["LANGSMITH_ENDPOINT"] = self.langsmith_endpoint
            os.environ["LANGCHAIN_ENDPOINT"] = self.langsmith_endpoint


@lru_cache
def get_settings() -> Settings:
    """缓存配置对象，避免重复解析环境变量。

    测试环境默认忽略 backend/.env，避免开发者本机私有配置污染单测结果。
    """
    if os.getenv("TONGTONG_TESTING") == "1":
        settings = Settings(_env_file=None)
    else:
        settings = Settings()
    settings.ensure_directories()
    settings.apply_runtime_env()
    return settings
