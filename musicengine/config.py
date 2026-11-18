"""All settings come from environment variables (or a .env file). Nothing is hard-coded."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # service
    app_version: str = "0.3.0"
    log_level: str = "INFO"
    public_base_url: str = "http://localhost:8000"
    api_token: str = ""                      # if set, requests need "Authorization: Bearer <token>"
    rate_limit_per_minute: int = 20          # per client IP, POST requests only; 0 = off
    allow_fault_injection: bool = False      # enables the X-Fault-Inject header (demo/testing only)

    # queue / state
    redis_url: str = "redis://localhost:6379/0"
    queue_name: str = "music-jobs"
    job_ttl_s: int = 7 * 24 * 3600
    worker_poll_s: float = 1.0
    max_attempts: int = 2                    # render retries for retryable failures

    # storage
    storage_backend: str = "s3"              # "s3" (MinIO/S3) or "local"
    local_storage_dir: str = "./data/outputs"
    s3_endpoint_url: str = "http://localhost:9000"
    s3_public_endpoint_url: str = ""         # endpoint used in returned links (defaults to s3_endpoint_url)
    s3_bucket: str = "music-outputs"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"
    s3_region: str = "us-east-1"
    link_expiry_s: int = 7 * 24 * 3600

    # audio
    soundfont_path: str = "/usr/share/sounds/sf2/FluidR3_GM.sf2"
    default_sample_rate: int = 48000
    default_target_lufs: float = -16.0
    true_peak_ceiling_dbtp: float = -1.0
    min_duration_s: float = 5.0
    max_duration_s: float = 300.0
    min_section_gap_s: float = 1.5
    duck_db: float = -10.0
    narration_max_bytes: int = 50_000_000
    narration_timeout_s: float = 30.0

    # planner (prompt -> plan)
    planner_provider: str = "rules"          # rules | mock | gemini | openai
    planner_model: str = "gemini-2.0-flash"
    planner_timeout_s: float = 15.0
    gemini_api_key: str = ""
    openai_api_key: str = ""

    # callbacks
    callback_secret: str = "change-me"
    callback_timeout_s: float = 10.0

    # cost model (USD) for the manifest
    compute_cost_per_hour_usd: float = 0.0   # e.g. VM price; 0 = free tier
    planner_cost_per_call_usd: float = 0.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
