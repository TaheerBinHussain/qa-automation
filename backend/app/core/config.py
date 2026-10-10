"""Application configuration loaded from environment variables."""
from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- General ---
    app_name: str = "QA Automation Platform"
    environment: str = "development"
    log_level: str = "INFO"
    api_prefix: str = "/api/v1"
    cors_origins: str = "http://localhost:3000"

    # --- Security ---
    secret_key: str = Field(default="change-me-in-production-please-32bytes!!")
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 7
    # Fernet key (urlsafe base64, 32 bytes) used by the local secret store.
    encryption_key: str = ""
    # Secret backend: "local" (encrypted, separate table) or "vault" (HashiCorp Vault KV v2).
    secret_backend: str = "local"
    vault_addr: str = ""
    vault_token: str = ""
    vault_mount: str = "secret"
    # Auth session storage-state lifetime (short-lived credentials).
    auth_session_ttl_minutes: int = 30

    # Sign-up is by invitation: the first account creates the installation, after that only an admin adds members
    # (Organization -> Members). True reopens public sign-up (each sign-up creates its own organization).
    open_signup: bool = False

    # --- Rate limiting ---
    rate_limit_auth_per_minute: int = 20
    rate_limit_api_per_minute: int = 600

    # --- Database / queue ---
    # No default: a process that forgot to configure its database must fail, never fall back to the real one
    # (2026-10-04: a test run that loaded settings before its conftest dropped the real database this way).
    database_url: str = ""
    redis_url: str = "redis://localhost:6380/0"
    celery_always_eager: bool = False

    # --- Object storage ---
    storage_backend: str = "s3"  # "s3" or "local"
    storage_local_path: str = "./data/objects"
    s3_endpoint_url: str = "http://localhost:9000"
    s3_access_key: str = "qa-access"
    s3_secret_key: str = "qa-secret-change-me"
    s3_bucket: str = "qa-evidence"
    s3_region: str = "us-east-1"
    # Server-side encryption for evidence at rest (e.g. "AES256" or "aws:kms" on AWS S3). Empty = bucket default.
    s3_sse: str = ""

    # --- LLM ---
    # One OpenAI-compatible chat-completions provider. The key is read from the environment (.env) only: never
    # hard-coded, logged, printed or stored (see services/llm/client.py, which registers it for redaction).
    llm_provider: str = "openai"  # "openai", "openai_compatible", or "heuristic" (no AI)
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    openai_api_key: str = ""
    groq_api_key: str = ""  # only used with llm_provider=groq (legacy)
    llm_model: str = "gpt-4o-mini"  # default for every stage
    # Per-stage models (empty = llm_model), so analysis can use a stronger model than generation.
    llm_model_generation: str = ""
    llm_model_discovery: str = ""
    llm_model_analysis: str = ""
    llm_model_run_analysis: str = ""
    llm_analysis_model: str = ""  # deprecated alias of llm_model_analysis
    # GPT-4o mini accepts images, so failure analysis can inspect screenshots with the same model.
    llm_vision_model: str = "gpt-4o-mini"
    # Model limits. GPT-4o mini: 128k-token context window, 16,384 output tokens.
    llm_context_window_tokens: int = 128000
    llm_max_output_tokens: int = 16384
    # True = shrink prompts to fit small quotas. False = send the full context; trim only if it would overflow.
    llm_compact_context: bool = False
    # "json_schema" (structured outputs, validated against the stage's schema) or "json_object".
    llm_structured_output: str = "json_schema"
    llm_timeout_seconds: int = 300
    llm_max_retries: int = 3
    llm_temperature: float = 0.2
    # Client-side rate limiter shared by all workers (Redis; per process if Redis is unreachable). 0 = no limit.
    # Defaults stay well inside OpenAI's entry paid tier for gpt-4o-mini (500 requests, 200k tokens per minute).
    llm_requests_per_minute: int = 300
    llm_tokens_per_minute: int = 150000
    llm_rate_limit_retries: int = 8
    llm_rate_limit_wait_max_seconds: float = 65.0
    # Identical prompts (same model, prompt version, input and image) reuse the stored answer.
    llm_cache_enabled: bool = True
    llm_cache_ttl_hours: int = 168
    # Max distinct failure clusters explained by AI per analysis job. 0 = unlimited.
    max_ai_failure_analyses: int = 0
    # Screenshots sent to the model are shrunk to fit this box (px) and sent at OpenAI's "low" detail, which bills a
    # fixed ~2.8k tokens per image on gpt-4o-mini instead of ~40k for a full-size page. "auto"/"high" for more detail.
    llm_image_max_px: int = 768
    llm_image_detail: str = "low"
    # USD per 1M tokens, for cost logging: JSON {"model": [input, output]}; merged over the built-in table.
    llm_prices: str = ""

    # --- Discovery / execution defaults ---
    allow_private_network_targets: bool = True
    discovery_max_pages_default: int = 25
    discovery_max_depth_default: int = 3
    execution_workers_default: int = 2
    execution_max_workers: int = 8
    step_timeout_ms_default: int = 10000
    test_timeout_ms_default: int = 120000
    navigation_timeout_ms_default: int = 45000
    browser_headless: bool = True

    # --- Sandbox preview for uploaded website code ---
    preview_sites_dir: str = "/srv/sites"
    preview_internal_host: str = "preview"   # how workers reach the preview server
    preview_public_host: str = "localhost"   # how people open previews in their browser
    preview_port_start: int = 9100
    preview_port_end: int = 9139

    # --- Retention ---
    default_retention_days: int = 90

    def llm_model_for(self, stage: str) -> str:
        """The model a pipeline stage uses: its own setting, else LLM_MODEL."""
        per_stage = {"test_generation": self.llm_model_generation, "manual_conversion": self.llm_model_generation,
                     "discovery_analysis": self.llm_model_discovery,
                     "failure_analysis": self.llm_model_analysis or self.llm_analysis_model,
                     "run_analysis": self.llm_model_run_analysis or self.llm_model_analysis or self.llm_analysis_model}
        return per_stage.get(stage) or self.llm_model

    @property
    def effective_llm_api_key(self) -> str:
        # Pick the key that belongs to the configured provider, so a leftover Groq key is never sent to OpenAI.
        if self.llm_api_key:
            return self.llm_api_key
        if self.llm_provider == "groq":
            return self.groq_api_key
        if self.llm_provider == "openai":
            return self.openai_api_key
        return self.openai_api_key or self.groq_api_key

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    if not s.database_url:
        raise RuntimeError("DATABASE_URL is not set (environment or .env); refusing to guess a database")
    return s


settings = get_settings()
