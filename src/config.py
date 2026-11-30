"""Validated local configuration; credentials never enter serialization or logs."""
from functools import lru_cache
from pathlib import Path
from typing import Literal
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]

class Settings(BaseSettings):
    def __init__(self, **values):
        # Explicit scratch workspaces are isolated by default. Environment-
        # configured deployments (Settings() / DS_WORKSPACE) retain .env.
        # Tests must opt into PostgreSQL explicitly and use a disposable DB.
        requested = values.get('workspace')
        if requested is not None and Path(requested).resolve() != ROOT:
            values.setdefault('_env_file', None)
            values.setdefault('platform_enabled', False)
            values.setdefault('worker_mode', 'single')
            values.setdefault('embedding_backend', 'local')
        super().__init__(**values)

    model_config = SettingsConfigDict(env_file=ROOT / '.env', env_file_encoding='utf-8', extra='ignore', case_sensitive=False, populate_by_name=True)
    workspace: Path = Field(default=ROOT, validation_alias='DS_WORKSPACE')
    api_key: SecretStr = SecretStr('')
    base_url: str = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
    main_model: str = 'qwen3.8-flash'
    analyst_model: str = 'qwen3.7-plus-2026-05-26'
    report_model: str = 'qwen3.7-plus-2026-05-26'
    main_enable_thinking: bool = False
    analyst_enable_thinking: bool = True
    report_enable_thinking: bool = False
    analyst_thinking_budget: int = 4096
    main_temperature: float | None = 0.1
    analyst_temperature: float | None = 0.1
    report_temperature: float | None = 0.1
    main_max_output_tokens: int = 4096
    analyst_max_output_tokens: int = 16384
    report_max_output_tokens: int = 8192
    model_timeout_seconds: int = Field(default=120, gt=0)
    task_timeout_seconds: int = Field(default=3600, gt=0)
    max_agent_steps: int = Field(default=1024, gt=0)
    max_tool_calls: int = Field(default=256, gt=0)
    # Independent rollout switches; old pickled Settings are read with getattr
    # at runtime so a rolling restart cannot mask the original task failure.
    perf_trace_enabled: bool = True
    auth_dedup_enabled: bool = True
    context_policy: Literal['off', 'shadow', 'enforce'] = 'enforce'
    context_summary_trigger_tokens: int = Field(default=24000, ge=4000)
    context_summary_keep_messages: int = Field(default=6, ge=2, le=40)
    workflow_fast_paths: bool = True
    auto_source_enabled: bool = True
    auto_source_workspaces: str = ''
    auto_source_router_model_enabled: bool = True
    auto_source_router_timeout_seconds: int = Field(default=8, ge=2, le=30)
    workflow_v2_enabled: bool = False
    workflow_max_nodes: int = Field(default=8, ge=1, le=8)
    workflow_max_parallel: int = Field(default=2, ge=1, le=2)
    workflow_node_attempts: int = Field(default=2, ge=1, le=2)
    workflow_max_model_calls: int = Field(default=12, ge=1, le=64)
    workflow_token_budget: int = Field(default=160000, ge=1000)
    workflow_timeout_seconds: int = Field(default=300, ge=10, le=3600)
    workflow_checkpoint_backend: Literal['sqlite', 'postgres', 'off'] = 'sqlite'
    workflow_role_profile: Literal['five', 'seven'] = 'seven'
    planner_model: str = ''
    retriever_model: str = ''
    sql_analyst_model: str = ''
    verifier_model: str = ''
    planner_max_output_tokens: int = Field(default=8192, ge=512, le=32768)
    retriever_max_output_tokens: int = Field(default=4096, ge=512, le=32768)
    sql_analyst_max_output_tokens: int = Field(default=8192, ge=512, le=32768)
    verifier_max_output_tokens: int = Field(default=8192, ge=512, le=32768)
    model_streaming_enabled: bool = True
    sse_stream_enabled: bool = True
    worker_concurrency: int = Field(default=1, ge=1, le=2)
    worker_mode: Literal['single', 'leased'] = 'single'
    worker_lease_seconds: int = Field(default=60, ge=6, le=600)
    worker_max_attempts: int = Field(default=3, ge=1, le=10)
    cluster_storage_id: str = ''
    worker_memory_reserve_mb: int = Field(default=1024, ge=256)
    workspace_daily_task_limit: int = Field(default=0, ge=0)
    warm_executor: bool = False
    max_upload_bytes: int = Field(default=1024 * 1024 * 1024, gt=0)
    max_task_input_bytes: int = Field(default=1024 * 1024 * 1024, gt=0)
    max_files_per_task: int = Field(default=10, gt=0)
    docker_image: str = 'ds-analysis:local'
    sandbox_timeout_seconds: int = Field(default=120, gt=0)
    sandbox_memory: str = '512m'
    sandbox_cpus: str = '1'
    sandbox_shared_volume: str = ''
    sandbox_shared_root: Path = Path('/sandbox')
    api_url: str = 'http://127.0.0.1:8000'
    embedding_backend: str = 'auto'
    kb_background_indexing: bool = False
    memory_experience_ttl_days: int = Field(default=90, ge=1, le=3650)
    reranker_model_path: str = ''
    reranker_dtype: Literal['float16', 'float32'] = 'float16'
    ollama_url: str = 'http://localhost:11434'
    ollama_embed_model: str = 'bge-m3:latest'
    # LLM-as-judge: empty model falls back to the main model. Only invoked
    # explicitly (scripts/eval_live.py --judge), never inside request paths.
    judge_model: str = ''
    # OpenTelemetry: empty endpoint keeps tracing fully off. The standard
    # OTEL_EXPORTER_OTLP_ENDPOINT env var is honored as a fallback.
    otel_endpoint: str = ''
    otel_service_name: str = 'ds-studio'
    # JSON list of fallback providers, e.g. [{"base_url": "...", "api_key": "..."}].
    # Primary provider is base_url/api_key; fallbacks are tried only on
    # transient failures (timeout/429/5xx), preserving the primary model name.
    llm_fallbacks: str = Field(default='', repr=False)
    # JSON map model -> [input_usd_per_m, output_usd_per_m] overriding defaults.
    pricing_overrides: str = ''
    platform_enabled: bool = False
    platform_db_host: str = ''
    platform_db_port: int = 0
    platform_db_name: str = ''
    platform_db_user: str = ''
    platform_db_password: SecretStr = SecretStr('')
    mcp_workspace_id: str = 'default'
    mcp_host: str = '127.0.0.1'
    mcp_port: int = Field(default=8001, ge=1, le=65535)
    mcp_issuer_url: str = ''
    mcp_jwks_url: str = ''
    mcp_resource_url: str = ''
    db_enabled: bool = False
    db_host: str = '127.0.0.1'
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = 'agent_conn'
    db_user: str = 'deepagent_user'
    db_password: SecretStr = SecretStr('')
    db_admin_user: str = ''
    db_admin_password: SecretStr = SecretStr('')
    db_restricted_user: str = 'seller_reader_1'
    db_restricted_password: SecretStr = SecretStr('')
    db_connect_timeout_seconds: int = Field(default=5, gt=0)
    db_statement_timeout_seconds: int = Field(default=120, gt=0)
    db_max_result_bytes: int = Field(default=1024**3, gt=0)
    db_max_result_rows: int = Field(default=1000000, gt=0)
    db_fetch_rows: int = Field(default=2000, gt=0, le=10000)
    db_dataset_dir: Path = Path('datasets/olist')

    @field_validator('main_temperature', 'analyst_temperature', 'report_temperature', mode='before')
    @classmethod
    def temperature_off_omits_the_parameter(cls, value):
        """Hosted models such as DashScope kimi-k3 reject any temperature value."""
        if isinstance(value, str) and value.strip().lower() in {'', 'off', 'none'}:
            return None
        return value

    @property
    def root(self) -> Path:
        return self.workspace.resolve()

    def ensure_directories(self) -> None:
        for name in ('input', 'script_output', 'report', 'KB', 'memory/analyst', 'memory/report_designer', 'state/sessions', 'state/tasks', 'state/indexes'):
            (self.root / name).mkdir(parents=True, exist_ok=True)

@lru_cache
def get_settings() -> Settings:
    return Settings()
