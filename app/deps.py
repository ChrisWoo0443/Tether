from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import authenticate_api_key
from app.models import Tenant
from app.rate_limit import RedisRateLimiter, retry_after_header


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory = request.app.state.sessionmaker
    async with factory() as session:
        yield session


async def get_current_tenant(
    session: Annotated[AsyncSession, Depends(get_session)],
    x_api_key: Annotated[str | None, Header()] = None,
) -> Tenant:
    return await authenticate_api_key(session, x_api_key)


async def enforce_rate_limit(
    request: Request,
    tenant: Annotated[Tenant, Depends(get_current_tenant)],
) -> Tenant:
    limiter: RedisRateLimiter = request.app.state.rate_limiter
    result = await limiter.allow(str(tenant.id), tenant.rate_limit_rps)
    if not result.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers={"Retry-After": retry_after_header(result.retry_after)},
        )
    return tenant
