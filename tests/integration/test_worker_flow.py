import httpx
import pytest
from sqlalchemy import text

from tests.conftest import create_endpoint, create_tenant, requires_infra
from worker.claim import claim_batch
from worker.deliver import process_delivery

pytestmark = [pytest.mark.integration, requires_infra]


async def _ingest(api_client, api_key: str, key: str) -> str:
    response = await api_client.post(
        "/v1/events",
        json={"event_type": "order.created", "payload": {"id": key}},
        headers={"X-API-Key": api_key, "Idempotency-Key": key},
    )
    assert response.status_code == 202, response.text
    return response.json()["delivery_ids"][0]


async def test_worker_claim_success_records_attempt(
    api_client, sessionmaker, receiver_server
) -> None:
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], f"{receiver_server}/webhook")
    delivery_id = await _ingest(api_client, tenant["api_key"], "ok-1")

    claimed = await claim_batch(sessionmaker, "worker-test", batch_size=25)
    assert [str(item.id) for item in claimed] == [delivery_id]

    async with httpx.AsyncClient() as client:
        await process_delivery(sessionmaker, client, claimed[0].id)

    listed = await api_client.get(
        "/v1/deliveries",
        headers={"X-API-Key": tenant["api_key"]},
        params={"status": "succeeded"},
    )
    assert listed.json()["items"][0]["id"] == delivery_id
    assert listed.json()["items"][0]["attempt_count"] == 1

    attempts = await api_client.get(
        f"/v1/deliveries/{delivery_id}/attempts",
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert attempts.status_code == 200
    history = attempts.json()
    assert len(history) == 1
    assert history[0]["http_status"] == 200
    assert history[0]["attempt_number"] == 1


async def test_worker_retry_dead_letter_and_replay(
    api_client, sessionmaker, receiver_server
) -> None:
    from receiver.main import state

    tenant = await create_tenant(api_client)
    await create_endpoint(
        api_client,
        tenant["api_key"],
        f"{receiver_server}/webhook",
        max_attempts=2,
    )
    delivery_id = await _ingest(api_client, tenant["api_key"], "fail-1")

    state.failure_rate = 1.0
    state.fail_status = 500

    async with httpx.AsyncClient() as client:
        claimed = await claim_batch(sessionmaker, "worker-retry", batch_size=25)
        assert len(claimed) == 1
        await process_delivery(sessionmaker, client, claimed[0].id)

        pending = await api_client.get(
            "/v1/deliveries",
            headers={"X-API-Key": tenant["api_key"]},
            params={"status": "pending"},
        )
        item = pending.json()["items"][0]
        assert item["attempt_count"] == 1
        assert item["last_http_status"] == 500

        async with sessionmaker() as session, session.begin():
            await session.execute(
                text("UPDATE deliveries SET next_attempt_at = NOW() WHERE id = :id"),
                {"id": claimed[0].id},
            )

        claimed_again = await claim_batch(sessionmaker, "worker-retry", batch_size=25)
        assert len(claimed_again) == 1
        await process_delivery(sessionmaker, client, claimed_again[0].id)

    dead = await api_client.get(
        "/v1/deliveries",
        headers={"X-API-Key": tenant["api_key"]},
        params={"status": "dead_letter"},
    )
    assert dead.json()["items"][0]["id"] == delivery_id
    assert dead.json()["items"][0]["attempt_count"] == 2

    replay = await api_client.post(
        f"/v1/deliveries/{delivery_id}/replay",
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert replay.status_code == 200
    assert replay.json()["status"] == "pending"
    assert replay.json()["attempt_count"] == 0

    state.failure_rate = 0.0
    async with httpx.AsyncClient() as client:
        claimed_replay = await claim_batch(sessionmaker, "worker-retry", batch_size=25)
        assert len(claimed_replay) == 1
        await process_delivery(sessionmaker, client, claimed_replay[0].id)

    succeeded = await api_client.get(
        "/v1/deliveries",
        headers={"X-API-Key": tenant["api_key"]},
        params={"status": "succeeded"},
    )
    assert succeeded.json()["items"][0]["id"] == delivery_id

    attempts = await api_client.get(
        f"/v1/deliveries/{delivery_id}/attempts",
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert len(attempts.json()) == 3


async def test_claim_skips_locked_rows(api_client, sessionmaker, receiver_server) -> None:
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], f"{receiver_server}/webhook")
    await _ingest(api_client, tenant["api_key"], "skip-1")
    await _ingest(api_client, tenant["api_key"], "skip-2")

    first = await claim_batch(sessionmaker, "worker-a", batch_size=1)
    second = await claim_batch(sessionmaker, "worker-b", batch_size=1)
    assert len(first) == 1
    assert len(second) == 1
    assert first[0].id != second[0].id
