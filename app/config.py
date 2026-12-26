from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://tether:tether@127.0.0.1:5432/tether"
    redis_url: str = "redis://127.0.0.1:6379/0"
    tether_admin_token: str | None = None

    worker_batch_size: int = 25
    worker_poll_interval_seconds: float = 0.5
    reaper_interval_seconds: float = 30.0
    stale_lock_seconds: int = 60
    worker_shutdown_timeout_seconds: float = 30.0

    db_pool_size: int = 10
    db_max_overflow: int = 10

    http_user_agent: str = "Tether/0.1"
    response_snippet_bytes: int = 512
    backoff_jitter_seconds: float = 1.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
