from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import get_settings
from app.db import create_engine, dispose_db
from app.rate_limit import RedisRateLimiter
from app.redis_client import close_redis, init_redis
from app.routers import deliveries, endpoints, events, health, metrics, tenants


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    engine = create_engine(settings)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    redis = init_redis(settings)

    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = sessionmaker
    app.state.redis = redis
    app.state.rate_limiter = RedisRateLimiter(redis)

    try:
        yield
    finally:
        await close_redis()
        await engine.dispose()
        await dispose_db()


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title="Tether",
        description="Fault-tolerant webhook ingestion and job queue engine",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Retry-After"],
    )
    application.include_router(health.router)
    application.include_router(tenants.router)
    application.include_router(endpoints.router)
    application.include_router(events.router)
    application.include_router(deliveries.router)
    application.include_router(metrics.router)
    return application


app = create_app()
