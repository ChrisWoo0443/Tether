from redis.asyncio import Redis

from app.config import Settings, get_settings

_redis: Redis | None = None


def init_redis(settings: Settings | None = None) -> Redis:
    global _redis
    cfg = settings or get_settings()
    _redis = Redis.from_url(cfg.redis_url, decode_responses=True)
    return _redis


def get_redis() -> Redis:
    if _redis is None:
        return init_redis()
    return _redis


async def close_redis() -> None:
    global _redis
    if _redis is not None:
        await _redis.aclose()
    _redis = None
