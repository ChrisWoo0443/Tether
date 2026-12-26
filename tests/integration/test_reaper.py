import pytest
from sqlalchemy import text

from tests.conftest import create_endpoint, create_tenant, requires_infra
from worker.claim import claim_batch
from worker.reaper import reap_stale_locks

pytestmark = [pytest.mark.integration, requires_infra]


async def test_reaper_recovers_stale_in_flight_locks(
    api_client, sessionmaker, receiver_server
) -> None:
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], f"{receiver_server}/webhook")
    ingested = await api_client.post(
        "/v1/events",
        json={"event_type": "reap.me", "payload": {}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": "reap-1"},
    )
    delivery_id = ingested.json()["delivery_ids"][0]

    claimed = await claim_batch(sessionmaker, "crashed-worker", batch_size=25)
    assert len(claimed) == 1

    async with sessionmaker() as session, session.begin():
        await session.execute(
            text(
                """
                    UPDATE deliveries
                    SET locked_at = NOW() - INTERVAL '120 seconds'
                    WHERE id = :id
                    """
            ),
            {"id": claimed[0].id},
        )

    recovered = await reap_stale_locks(sessionmaker, stale_seconds=60)
    assert [str(item) for item in recovered] == [delivery_id]

    listed = await api_client.get(
        "/v1/deliveries",
        headers={"X-API-Key": tenant["api_key"]},
        params={"status": "pending"},
    )
    item = listed.json()["items"][0]
    assert item["id"] == delivery_id
    assert item["locked_at"] is None
    assert item["locked_by"] is None

    claimed_again = await claim_batch(sessionmaker, "healthy-worker", batch_size=25)
    assert len(claimed_again) == 1
    assert str(claimed_again[0].id) == delivery_id


async def test_reaper_leaves_fresh_locks_alone(api_client, sessionmaker, receiver_server) -> None:
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], f"{receiver_server}/webhook")
    await api_client.post(
        "/v1/events",
        json={"event_type": "stay.locked", "payload": {}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": "reap-2"},
    )
    claimed = await claim_batch(sessionmaker, "busy-worker", batch_size=25)
    assert len(claimed) == 1

    recovered = await reap_stale_locks(sessionmaker, stale_seconds=60)
    assert recovered == []

    listed = await api_client.get(
        "/v1/deliveries",
        headers={"X-API-Key": tenant["api_key"]},
        params={"status": "in_flight"},
    )
    assert listed.json()["items"][0]["locked_by"] == "busy-worker"
