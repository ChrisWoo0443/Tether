import asyncio

import pytest

from tests.conftest import create_endpoint, create_tenant, requires_infra

pytestmark = [pytest.mark.integration, requires_infra]


async def test_concurrent_duplicate_ingests_create_one_event(api_client) -> None:
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], "http://example.test/a")
    await create_endpoint(api_client, tenant["api_key"], "http://example.test/b")

    headers = {"X-API-Key": tenant["api_key"], "Idempotency-Key": "concurrent-1"}
    payload = {"event_type": "burst", "payload": {"ok": True}}

    responses = await asyncio.gather(
        *[api_client.post("/v1/events", json=payload, headers=headers) for _ in range(20)]
    )

    statuses = [response.status_code for response in responses]
    assert statuses.count(202) == 1
    assert statuses.count(200) == 19
    event_ids = {response.json()["event_id"] for response in responses}
    assert len(event_ids) == 1

    listed = await api_client.get(
        "/v1/deliveries",
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 2
