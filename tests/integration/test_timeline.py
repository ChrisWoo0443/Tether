import httpx
import pytest
from sqlalchemy import text

from tests.conftest import create_endpoint, create_tenant, requires_infra
from worker.claim import claim_batch
from worker.deliver import process_delivery
from worker.reaper import reap_stale_locks

pytestmark = [pytest.mark.integration, requires_infra]


async def test_delivery_timeline_table_exists(sessionmaker) -> None:
    async with sessionmaker() as session:
        result = await session.execute(
            text(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_name = 'delivery_timeline'
                ORDER BY column_name
                """
            )
        )
        columns = [row[0] for row in result]
    assert columns == ["delivery_id", "detail", "id", "kind", "occurred_at"]


async def test_ingest_writes_queued_timeline(api_client, sessionmaker) -> None:
    tenant = await create_tenant(api_client)
    endpoint = await create_endpoint(api_client, tenant["api_key"], "http://example.test/hook")
    response = await api_client.post(
        "/v1/events",
        json={"event_type": "invoice.paid", "payload": {"amount": 42}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": "tl-1"},
    )
    delivery_id = response.json()["delivery_ids"][0]
    async with sessionmaker() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT kind, detail FROM delivery_timeline WHERE delivery_id = :id ORDER BY id"
                ),
                {"id": delivery_id},
            )
        ).mappings().all()
    assert [row["kind"] for row in rows] == ["queued"]
    assert rows[0]["detail"]["event_id"] == response.json()["event_id"]
    assert rows[0]["detail"]["endpoint_url"] == endpoint["url"]


async def test_duplicate_ingest_does_not_write_second_queued_row(api_client, sessionmaker) -> None:
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], "http://example.test/hook")
    headers = {"X-API-Key": tenant["api_key"], "Idempotency-Key": "tl-dup"}
    payload = {"event_type": "order.created", "payload": {"n": 1}}
    first = await api_client.post("/v1/events", json=payload, headers=headers)
    second = await api_client.post("/v1/events", json=payload, headers=headers)
    delivery_id = first.json()["delivery_ids"][0]
    assert second.status_code == 200
    async with sessionmaker() as session:
        count = await session.scalar(
            text("SELECT COUNT(*) FROM delivery_timeline WHERE delivery_id = :id"),
            {"id": delivery_id},
        )
    assert count == 1


async def _kinds(sessionmaker, delivery_id: str) -> list[str]:
    async with sessionmaker() as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT kind FROM delivery_timeline
                    WHERE delivery_id = :id
                    ORDER BY occurred_at, id
                    """
                ),
                {"id": delivery_id},
            )
        ).all()
    return [row[0] for row in rows]


async def test_successful_run_records_claim_post_attempt_success(
    api_client, sessionmaker, receiver_server
) -> None:
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], f"{receiver_server}/webhook")
    ingested = await api_client.post(
        "/v1/events",
        json={"event_type": "order.created", "payload": {"id": "ok"}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": "tl-ok"},
    )
    delivery_id = ingested.json()["delivery_ids"][0]
    claimed = await claim_batch(sessionmaker, "worker-test", batch_size=25)
    async with httpx.AsyncClient() as client:
        await process_delivery(sessionmaker, client, claimed[0].id)
    assert await _kinds(sessionmaker, delivery_id) == [
        "queued",
        "claimed",
        "post_started",
        "attempt_finished",
        "succeeded",
    ]


async def test_failed_attempt_with_tries_left_records_retry(
    api_client, sessionmaker, receiver_server
) -> None:
    from receiver.main import state

    tenant = await create_tenant(api_client)
    await create_endpoint(
        api_client, tenant["api_key"], f"{receiver_server}/webhook", max_attempts=2
    )
    ingested = await api_client.post(
        "/v1/events",
        json={"event_type": "order.created", "payload": {}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": "tl-retry"},
    )
    delivery_id = ingested.json()["delivery_ids"][0]
    state.failure_rate = 1.0
    claimed = await claim_batch(sessionmaker, "worker-retry", batch_size=25)
    async with httpx.AsyncClient() as client:
        await process_delivery(sessionmaker, client, claimed[0].id)
    kinds = await _kinds(sessionmaker, delivery_id)
    assert "retry_scheduled" in kinds
    assert "dead_letter" not in kinds


async def test_reaper_records_reaped(api_client, sessionmaker, receiver_server) -> None:
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], f"{receiver_server}/webhook")
    ingested = await api_client.post(
        "/v1/events",
        json={"event_type": "reap.me", "payload": {}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": "tl-reap"},
    )
    delivery_id = ingested.json()["delivery_ids"][0]
    claimed = await claim_batch(sessionmaker, "crashed-worker", batch_size=25)
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text("UPDATE deliveries SET locked_at = NOW() - INTERVAL '120 seconds' WHERE id = :id"),
            {"id": claimed[0].id},
        )
    await reap_stale_locks(sessionmaker, stale_seconds=60)
    assert (await _kinds(sessionmaker, delivery_id))[-1] == "reaped"


async def test_replay_records_replayed(api_client, sessionmaker, receiver_server) -> None:
    from receiver.main import state

    tenant = await create_tenant(api_client)
    await create_endpoint(
        api_client, tenant["api_key"], f"{receiver_server}/webhook", max_attempts=1
    )
    ingested = await api_client.post(
        "/v1/events",
        json={"event_type": "order.created", "payload": {}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": "tl-replay"},
    )
    delivery_id = ingested.json()["delivery_ids"][0]
    state.failure_rate = 1.0
    claimed = await claim_batch(sessionmaker, "worker-replay", batch_size=25)
    async with httpx.AsyncClient() as client:
        await process_delivery(sessionmaker, client, claimed[0].id)
    replay = await api_client.post(
        f"/v1/deliveries/{delivery_id}/replay",
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert replay.status_code == 200
    assert (await _kinds(sessionmaker, delivery_id))[-1] == "replayed"


async def _finish_success(api_client, sessionmaker, receiver_server, key: str):
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], f"{receiver_server}/webhook")
    ingested = await api_client.post(
        "/v1/events",
        json={"event_type": "order.created", "payload": {}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": key},
    )
    delivery_id = ingested.json()["delivery_ids"][0]
    claimed = await claim_batch(sessionmaker, "worker-api", batch_size=25)
    async with httpx.AsyncClient() as client:
        await process_delivery(sessionmaker, client, claimed[0].id)
    return tenant, delivery_id


async def test_timeline_requires_api_key(api_client) -> None:
    response = await api_client.get("/v1/deliveries/00000000-0000-0000-0000-000000000001/timeline")
    assert response.status_code == 401


async def test_timeline_recorded_success(api_client, sessionmaker, receiver_server) -> None:
    tenant, delivery_id = await _finish_success(
        api_client, sessionmaker, receiver_server, "tl-api-ok"
    )
    response = await api_client.get(
        f"/v1/deliveries/{delivery_id}/timeline",
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "recorded"
    assert [step["kind"] for step in body["steps"]] == [
        "queued",
        "claimed",
        "post_started",
        "attempt_finished",
        "succeeded",
    ]
    assert body["steps"][0]["action"] == "Stored and waiting for a worker to claim it."
    assert body["steps"][0]["inferred"] is False


async def test_timeline_reconstructs_when_no_rows(
    api_client, sessionmaker, receiver_server
) -> None:
    tenant, delivery_id = await _finish_success(
        api_client, sessionmaker, receiver_server, "tl-recon"
    )
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text("DELETE FROM delivery_timeline WHERE delivery_id = :id"),
            {"id": delivery_id},
        )
    response = await api_client.get(
        f"/v1/deliveries/{delivery_id}/timeline",
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert response.status_code == 200
    assert response.json()["source"] == "reconstructed"
    assert response.json()["steps"][0]["inferred"] is True


async def test_timeline_pending_returns_409(api_client) -> None:
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], "http://example.test/hook")
    ingested = await api_client.post(
        "/v1/events",
        json={"event_type": "order.created", "payload": {}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": "tl-pending"},
    )
    delivery_id = ingested.json()["delivery_ids"][0]
    response = await api_client.get(
        f"/v1/deliveries/{delivery_id}/timeline",
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert response.status_code == 409


async def test_timeline_other_tenant_returns_404(api_client, sessionmaker, receiver_server) -> None:
    tenant, delivery_id = await _finish_success(
        api_client, sessionmaker, receiver_server, "tl-owner"
    )
    other = await create_tenant(api_client, name="other")
    response = await api_client.get(
        f"/v1/deliveries/{delivery_id}/timeline",
        headers={"X-API-Key": other["api_key"]},
    )
    assert tenant["api_key"] != other["api_key"]
    assert response.status_code == 404


async def test_partial_recorded_log_does_not_reconstruct(
    api_client, sessionmaker, receiver_server
) -> None:
    tenant, delivery_id = await _finish_success(
        api_client, sessionmaker, receiver_server, "tl-partial"
    )
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text("DELETE FROM delivery_timeline WHERE delivery_id = :id AND kind <> 'queued'"),
            {"id": delivery_id},
        )
    response = await api_client.get(
        f"/v1/deliveries/{delivery_id}/timeline",
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert response.json()["source"] == "recorded"
    assert [step["kind"] for step in response.json()["steps"]] == ["queued"]


async def test_replay_of_unrecorded_delivery_starts_recorded_timeline(
    api_client, sessionmaker, receiver_server
) -> None:
    from receiver.main import state

    tenant = await create_tenant(api_client)
    await create_endpoint(
        api_client, tenant["api_key"], f"{receiver_server}/webhook", max_attempts=1
    )
    ingested = await api_client.post(
        "/v1/events",
        json={"event_type": "order.created", "payload": {}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": "tl-old-replay"},
    )
    delivery_id = ingested.json()["delivery_ids"][0]
    state.failure_rate = 1.0
    claimed = await claim_batch(sessionmaker, "worker-old", batch_size=25)
    async with httpx.AsyncClient() as client:
        await process_delivery(sessionmaker, client, claimed[0].id)
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text("DELETE FROM delivery_timeline WHERE delivery_id = :id"),
            {"id": delivery_id},
        )
    replay = await api_client.post(
        f"/v1/deliveries/{delivery_id}/replay",
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert replay.status_code == 200
    state.failure_rate = 0.0
    claimed_again = await claim_batch(sessionmaker, "worker-old", batch_size=25)
    async with httpx.AsyncClient() as client:
        await process_delivery(sessionmaker, client, claimed_again[0].id)
    response = await api_client.get(
        f"/v1/deliveries/{delivery_id}/timeline",
        headers={"X-API-Key": tenant["api_key"]},
    )
    body = response.json()
    assert body["source"] == "recorded"
    assert body["steps"][0]["kind"] == "replayed"
