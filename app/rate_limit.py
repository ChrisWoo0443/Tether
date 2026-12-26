from __future__ import annotations

import math
from dataclasses import dataclass

from redis.asyncio import Redis

# Atomic token bucket. KEYS[1] is the tenant bucket.
# ARGV[1] = refill rate (tokens / second)
# ARGV[2] = burst capacity
# ARGV[3] = tokens requested
TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local rate = tonumber(ARGV[1])
local burst = tonumber(ARGV[2])
local requested = tonumber(ARGV[3])

local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000.0

local data = redis.call('HMGET', key, 'tokens', 'updated_at')
local tokens = tonumber(data[1])
local updated_at = tonumber(data[2])

if tokens == nil or updated_at == nil then
  tokens = burst
  updated_at = now
end

local elapsed = now - updated_at
if elapsed < 0 then
  elapsed = 0
end

tokens = math.min(burst, tokens + (elapsed * rate))
updated_at = now

local allowed = 0
local retry_after = 0.0

if tokens >= requested then
  tokens = tokens - requested
  allowed = 1
else
  local deficit = requested - tokens
  if rate > 0 then
    retry_after = deficit / rate
  else
    retry_after = 1.0
  end
end

redis.call('HSET', key, 'tokens', tokens, 'updated_at', updated_at)
local ttl = 60
if rate > 0 then
  ttl = math.max(60, math.ceil((burst / rate) * 2))
end
redis.call('EXPIRE', key, ttl)

return {allowed, tostring(tokens), tostring(retry_after)}
"""


@dataclass(frozen=True)
class TokenBucketState:
    tokens: float
    updated_at: float


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    remaining: float
    retry_after: float


def apply_token_bucket(
    state: TokenBucketState | None,
    *,
    now: float,
    rate: float,
    burst: float,
    requested: float = 1.0,
) -> tuple[TokenBucketState, RateLimitResult]:
    """Pure token-bucket step matching TOKEN_BUCKET_LUA."""
    if rate <= 0 or burst <= 0:
        raise ValueError("rate and burst must be > 0")

    if state is None:
        tokens = burst
        updated_at = now
    else:
        tokens = state.tokens
        updated_at = state.updated_at

    elapsed = max(0.0, now - updated_at)
    tokens = min(burst, tokens + (elapsed * rate))
    updated_at = now

    if tokens >= requested:
        tokens -= requested
        result = RateLimitResult(allowed=True, remaining=tokens, retry_after=0.0)
    else:
        deficit = requested - tokens
        retry_after = deficit / rate
        result = RateLimitResult(allowed=False, remaining=tokens, retry_after=retry_after)

    return TokenBucketState(tokens=tokens, updated_at=updated_at), result


def retry_after_header(retry_after: float) -> str:
    return str(max(1, math.ceil(retry_after)))


class RedisRateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._script = redis.register_script(TOKEN_BUCKET_LUA)

    async def allow(self, tenant_id: str, rate_rps: int, requested: int = 1) -> RateLimitResult:
        rate = float(rate_rps)
        burst = float(max(rate_rps, 1))
        raw = await self._script(
            keys=[f"tether:rl:{tenant_id}"],
            args=[rate, burst, requested],
        )
        allowed = int(raw[0]) == 1
        remaining = float(raw[1])
        retry_after = float(raw[2])
        return RateLimitResult(allowed=allowed, remaining=remaining, retry_after=retry_after)
