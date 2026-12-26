import pytest

from app.rate_limit import (
    RateLimitResult,
    RedisRateLimiter,
    TokenBucketState,
    apply_token_bucket,
    retry_after_header,
)
from tests.conftest import REDIS_UP


def test_token_bucket_starts_full_and_consumes() -> None:
    state, result = apply_token_bucket(None, now=100.0, rate=10.0, burst=10.0)
    assert result.allowed is True
    assert result.remaining == 9.0
    assert state.tokens == 9.0


def test_token_bucket_denies_when_empty_and_reports_retry_after() -> None:
    state = TokenBucketState(tokens=0.0, updated_at=50.0)
    _, result = apply_token_bucket(state, now=50.0, rate=2.0, burst=2.0)
    assert result == RateLimitResult(allowed=False, remaining=0.0, retry_after=0.5)
    assert retry_after_header(result.retry_after) == "1"


def test_token_bucket_refills_over_time_without_exceeding_burst() -> None:
    state = TokenBucketState(tokens=0.0, updated_at=0.0)
    state, result = apply_token_bucket(state, now=0.25, rate=4.0, burst=4.0)
    assert result.allowed is True
    assert result.remaining == pytest.approx(0.0)

    state, result = apply_token_bucket(state, now=10.0, rate=4.0, burst=4.0)
    assert result.allowed is True
    assert result.remaining == pytest.approx(3.0)


def test_token_bucket_rejects_non_positive_rate() -> None:
    with pytest.raises(ValueError):
        apply_token_bucket(None, now=1.0, rate=0.0, burst=1.0)


@pytest.mark.asyncio
@pytest.mark.skipif(not REDIS_UP, reason="Redis is required to execute the Lua token bucket")
async def test_redis_lua_token_bucket_is_atomic(redis_client) -> None:
    limiter = RedisRateLimiter(redis_client)
    tenant_id = "unit-lua-tenant"

    first = await limiter.allow(tenant_id, rate_rps=1)
    second = await limiter.allow(tenant_id, rate_rps=1)

    assert first.allowed is True
    assert second.allowed is False
    assert second.retry_after > 0
