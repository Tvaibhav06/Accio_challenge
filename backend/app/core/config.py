from __future__ import annotations

from functools import lru_cache
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database
    database_url: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/accio_ndr"
    )

    # Dellivery TMS Sandbox
    tms_base_url: str = Field(default="https://d2fx6o52qv8n2b.cloudfront.net")
    tms_api_key: str = Field(default="")
    tms_request_timeout_seconds: float = Field(default=10.0)

    # Security & Encryption
    tenant_hmac_secret: str = Field(default="dev-insecure-hmac-secret-change-in-prod-32bytes")
    key_encryption_secret: str = Field(default="dev-insecure-encryption-secret-change-in-prod")
    jwt_secret: str = Field(default="dev-insecure-jwt-secret-change-in-prod-32bytes")

    # LLM Provider Adapter
    llm_provider: str = Field(default="local")  # local | gemini | openai
    llm_model: str = Field(default="deterministic-v1")
    llm_api_key: str = Field(default="")
    openai_base_url: str = Field(default="https://api.openai.com/v1")
    llm_timeout_seconds: float = Field(default=6.0)

    # Feature flags
    enable_eval_hooks: bool = Field(default=True)
    demo_auth_enabled: bool = Field(default=True)
    enable_simulator_ndr_create: bool = Field(default=True)

    # Polling, Reconciliation & Rate-Limit Budget
    poll_interval_seconds: int = Field(default=60)
    poll_pages_per_tick: int = Field(default=3)
    full_reconcile_interval_minutes: int = Field(default=30)
    tms_rpm_ceiling: int = Field(default=25)
    high_priority_reserve_rpm: int = Field(default=10)
    low_priority_max_rpm: int = Field(default=15)
    sync_eval_timeout_seconds: float = Field(default=25.0)

    # Timers, Retention & Unit Economics
    no_reply_reminder_minutes: float = Field(default=30.0)
    no_reply_escalate_minutes: float = Field(default=60.0)
    eval_credential_ttl_hours: int = Field(default=24)
    active_retention_days: int = Field(default=30)
    archive_retention_days: int = Field(default=90)
    wa_session_cost_inr: float = Field(default=0.15)
    other_ops_cost_per_rescue_inr: float = Field(default=0.0)
    cost_threshold_inr: float = Field(default=10.0)
    cors_origins: str = Field(default="http://localhost:5173,http://localhost:8000")

    # Worker config
    enable_embedded_worker: bool = Field(default=False)
    worker_id: str = Field(default="worker-local-1")
    worker_lease_seconds: int = Field(default=60)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
