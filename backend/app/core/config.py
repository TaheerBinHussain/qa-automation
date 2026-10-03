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

    # --- Rate limiting ---
    rate_limit_auth_per_minute: int = 20
    rate_limit_api_per_minute: int = 600

    # --- Database / queue ---
    database_url: str = "postgresql+psycopg://qa:qa@localhost:5433/qa"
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
    # Any OpenAI-compatible chat-completions endpoint. Defaults to OpenAI GPT-4o mini.
    llm_provider: str = "openai"  # "openai", "groq", "openai_compatible", or "heuristic"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    openai_api_key: str = ""
    groq_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    # GPT-4o mini accepts images, so failure analysis can inspect screenshots with the same model.
    llm_vision_model: str = "gpt-4o-mini"
    # Optional separate model for failure/run analysis (spreads load across per-model quotas).
    llm_analysis_model: str = ""
    # Model limits. GPT-4o mini: 128k-token context window, 16,384 output tokens.
    llm_context_window_tokens: int = 128000
    llm_max_output_tokens: int = 16384
    # True = shrink prompts to fit small free-tier quotas (e.g. Groq's 8000 tokens/minute).
    # False = send the full Application Map, requirements and evidence; trim only as a last resort
    # when a single request would not fit the model's context window.
    llm_compact_context: bool = False
    # Optional backup OpenAI-compatible provider used when the primary is unavailable or out of quota
    # (e.g. Google Gemini: https://generativelanguage.googleapis.com/v1beta/openai , model gemini-flash-latest).
    llm_fallback_base_url: str = ""
    llm_fallback_api_key: str = ""
    llm_fallback_model: str = ""
    llm_fallback_tokens_per_minute: int = 0
    # A full 16k-token answer takes a few minutes to stream, so allow for it.
    llm_timeout_seconds: int = 300
    llm_max_retries: int = 3
    llm_temperature: float = 0.2
    # Client-side tokens-per-minute pacing. 0 = none: OpenAI's paid tiers allow 200k+ TPM for gpt-4o-mini, and any
    # 429 is still waited out using the provider's retry hint. Set 8000 (with LLM_COMPACT_CONTEXT=true) for Groq free tier.
    llm_tokens_per_minute: int = 0
    # Max distinct failures explained by the AI per analysis job (the rest use rule-based analysis). 0 = unlimited.
    max_ai_failure_analyses: int = 0
    llm_rate_limit_retries: int = 8
    llm_rate_limit_wait_max_seconds: float = 65.0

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
    return Settings()


settings = get_settings()
