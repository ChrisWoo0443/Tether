from __future__ import annotations

import asyncio
import os
import socket
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_SQL = (ROOT / "sql" / "schema.sql").read_text(encoding="utf-8")

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://tether:tether@127.0.0.1:5432/tether",
)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ["PRIVATE_ENDPOINT_HOSTS"] = "127.0.0.1"

DATABASE_URL = os.environ["DATABASE_URL"]
REDIS_URL = os.environ["REDIS_URL"]
ASYNCPG_DSN = DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")


def _postgres_available() -> bool:
    async def ping() -> bool:
        try:
            conn = await asyncpg.connect(ASYNCPG_DSN, timeout=2)
            await conn.close()
            return True
        except Exception:
            return False

    return asyncio.run(ping())


def _redis_available() -> bool:
    async def ping() -> bool:
        client = Redis.from_url(REDIS_URL, decode_responses=True)
        try:
            return bool(await client.ping())
        except Exception:
            return False
        finally:
            await client.aclose()

    return asyncio.run(ping())


POSTGRES_UP = _postgres_available()
REDIS_UP = _redis_available()
INFRA_UP = POSTGRES_UP and REDIS_UP

requires_infra = pytest.mark.skipif(
    not INFRA_UP,
    reason="PostgreSQL and Redis are required for integration tests",
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "integration: tests that need Postgres and Redis")


@pytest.fixture(scope="session")
def infra_available() -> bool:
    return INFRA_UP


@pytest_asyncio.fixture
async def pg_conn() -> AsyncIterator[asyncpg.Connection]:
    if not POSTGRES_UP:
        pytest.skip("PostgreSQL is not available")
    conn = await asyncpg.connect(ASYNCPG_DSN)
    try:
        yield conn
    finally:
        await conn.close()


@pytest.fixture(scope="session", autouse=True)
def prepare_schema() -> None:
    if not POSTGRES_UP:
        return

    async def apply() -> None:
        conn = await asyncpg.connect(ASYNCPG_DSN)
        try:
            await conn.execute("DROP SCHEMA public CASCADE")
            await conn.execute("CREATE SCHEMA public")
            await conn.execute(SCHEMA_SQL)
        finally:
            await conn.close()

    asyncio.run(apply())


@pytest_asyncio.fixture
async def db_engine():
    if not POSTGRES_UP:
        pytest.skip("PostgreSQL is not available")
    engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def sessionmaker(db_engine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db_engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def redis_client() -> AsyncIterator[Redis]:
    if not REDIS_UP:
        pytest.skip("Redis is not available")
    client = Redis.from_url(REDIS_URL, decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


@pytest_asyncio.fixture(autouse=True)
async def clean_state() -> AsyncIterator[None]:
    if POSTGRES_UP:
        conn = await asyncpg.connect(ASYNCPG_DSN)
        try:
            await conn.execute(
                """
                TRUNCATE delivery_timeline, delivery_attempts, deliveries,
                    events, endpoints, tenants
                RESTART IDENTITY CASCADE
                """
            )
        finally:
            await conn.close()
    if REDIS_UP:
        client = Redis.from_url(REDIS_URL, decode_responses=True)
        try:
            await client.flushdb()
        finally:
            await client.aclose()
    yield


@pytest_asyncio.fixture
async def api_client() -> AsyncIterator[AsyncClient]:
    if not INFRA_UP:
        pytest.skip("PostgreSQL and Redis are required")
    from app.config import get_settings
    from app.main import create_app

    get_settings.cache_clear()
    application = create_app()
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest_asyncio.fixture
async def receiver_server() -> AsyncIterator[str]:
    import uvicorn

    from receiver.main import app as receiver_app
    from receiver.main import state

    state.failure_rate = 0.0
    state.latency_ms = 0
    state.fail_status = 500

    port = free_port()
    config = uvicorn.Config(
        receiver_app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="on",
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    for _ in range(50):
        if server.started:
            break
        await asyncio.sleep(0.05)
    if not server.started:
        server.should_exit = True
        await task
        raise RuntimeError("mock receiver failed to start")
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


async def create_tenant(client: AsyncClient, **kwargs) -> dict:
    payload = {"name": "acme", "rate_limit_rps": 1000, **kwargs}
    response = await client.post("/v1/tenants", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def create_endpoint(client: AsyncClient, api_key: str, url: str, **kwargs) -> dict:
    payload = {
        "url": url,
        "signing_secret": "test-signing-secret",
        "max_attempts": 5,
        "timeout_ms": 2000,
        **kwargs,
    }
    response = await client.post(
        "/v1/endpoints",
        json=payload,
        headers={"X-API-Key": api_key},
    )
    assert response.status_code == 201, response.text
    return response.json()
