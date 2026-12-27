from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://tether:tether@127.0.0.1:5432/tether"
    redis_url: str = "redis://127.0.0.1:6379/0"
    tether_admin_token: str | None = None
    cors_origins: str = (
        "http://localhost:5173,http://127.0.0.1:5173,"
        "http://localhost:4173,http://127.0.0.1:4173,"
        "http://localhost:3000,http://127.0.0.1:3000"
    )

    # Comma-separated hostnames that may resolve to private addresses (local development).
    private_endpoint_hosts: str = ""

    def private_endpoint_host_list(self) -> list[str]:
        return [host.strip() for host in self.private_endpoint_hosts.split(",") if host.strip()]

    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    worker_batch_size: int = 25
    worker_concurrency: int = Field(default=50, ge=1)
    worker_poll_interval_seconds: float = 0.5
    reaper_interval_seconds: float = 30.0
    stale_lock_seconds: int = 90
    worker_shutdown_timeout_seconds: float = 30.0

    db_pool_size: int = 10
    db_max_overflow: int = 10

    http_user_agent: str = "Tether/0.1"
    response_snippet_bytes: int = 512
    backoff_jitter_seconds: float = 1.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
