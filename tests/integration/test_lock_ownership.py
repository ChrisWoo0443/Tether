import asyncio

import httpx
import pytest
from sqlalchemy import text

from tests.conftest import create_endpoint, create_tenant, requires_infra
from worker.claim import claim_batch
from worker.deliver import process_delivery

pytestmark = [pytest.mark.integration, requires_infra]


async def _queue_one(api_client, url: str, **endpoint) -> None:
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], url, **endpoint)
    response = await api_client.post(
        "/v1/events",
        json={"event_type": "order.created", "payload": {}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": "own-1"},
    )
    assert response.status_code == 202, response.text


async def _expire_lock(sessionmaker) -> None:
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text("UPDATE deliveries SET status = 'pending', locked_at = NULL, locked_by = NULL")
        )


async def _delivery(sessionmaker):
    async with sessionmaker() as session:
        query = text("SELECT status, attempt_count, locked_by FROM deliveries")
        return (await session.execute(query)).one()


async def test_stale_claim_is_not_sent(api_client, sessionmaker, receiver_server) -> None:
    from receiver.main import _received

    await _queue_one(api_client, f"{receiver_server}/webhook")
    stale = (await claim_batch(sessionmaker, "worker-a"))[0]
    await _expire_lock(sessionmaker)
    await claim_batch(sessionmaker, "worker-a")
    _received.clear()

    async with httpx.AsyncClient() as client:
        await process_delivery(sessionmaker, client, stale)

    assert len(_received) == 0
    assert (await _delivery(sessionmaker)).status == "in_flight"


async def test_result_from_lost_lock_does_not_overwrite(
    api_client, sessionmaker, receiver_server
) -> None:
    from receiver.main import state

    await _queue_one(api_client, f"{receiver_server}/webhook", timeout_ms=5000)
    state.latency_ms = 300
    claim = (await claim_batch(sessionmaker, "worker-slow"))[0]

    async with httpx.AsyncClient() as client:
        sending = asyncio.create_task(process_delivery(sessionmaker, client, claim))
        await asyncio.sleep(0.15)
        await _expire_lock(sessionmaker)
        await claim_batch(sessionmaker, "worker-new")
        await sending

    delivery = await _delivery(sessionmaker)
    assert (delivery.status, delivery.attempt_count, delivery.locked_by) == (
        "in_flight",
        0,
        "worker-new",
    )
    async with sessionmaker() as session:
        assert await session.scalar(text("SELECT COUNT(*) FROM delivery_attempts")) == 1


async def test_timeout_bounds_the_whole_request(api_client, sessionmaker) -> None:
    async def drip(reader, writer) -> None:
        await reader.read(1024)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n")
        try:
            for _ in range(20):
                writer.write(b"x")
                await writer.drain()
                await asyncio.sleep(0.1)
        except ConnectionError:
            pass
        writer.close()

    server = await asyncio.start_server(drip, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        await _queue_one(api_client, f"http://127.0.0.1:{port}/", timeout_ms=300)
        claim = (await claim_batch(sessionmaker, "worker-drip"))[0]
        async with httpx.AsyncClient() as client:
            await process_delivery(sessionmaker, client, claim)

    async with sessionmaker() as session:
        error = await session.scalar(text("SELECT error FROM delivery_attempts"))
    assert error is not None and error.startswith("timeout")
