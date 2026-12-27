import pytest

from tests.conftest import create_endpoint, create_tenant, requires_infra

pytestmark = [pytest.mark.integration, requires_infra]

HOOK = "http://example.test/hook"


async def _setup(api_client):
    tenant = await create_tenant(api_client)
    headers = {"X-API-Key": tenant["api_key"]}
    endpoint = await create_endpoint(api_client, tenant["api_key"], HOOK)
    return headers, f"/v1/endpoints/{endpoint['id']}", endpoint


async def _ingest(api_client, headers, key: str) -> list[str]:
    response = await api_client.post(
        "/v1/events",
        json={"event_type": "order.created", "payload": {}},
        headers={**headers, "Idempotency-Key": key},
    )
    return response.json()["delivery_ids"]


async def test_list_returns_endpoints_without_secrets(api_client) -> None:
    headers, _, endpoint = await _setup(api_client)
    response = await api_client.get("/v1/endpoints", headers=headers)
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [endpoint["id"]]
    assert "signing_secret" not in response.json()[0]


async def test_disabled_endpoint_gets_no_new_events(api_client) -> None:
    headers, path, _ = await _setup(api_client)
    response = await api_client.patch(path, json={"is_active": False}, headers=headers)
    assert response.status_code == 200
    assert response.json()["is_active"] is False
    assert response.json()["url"] == HOOK
    assert await _ingest(api_client, headers, "disabled") == []


async def test_update_rejects_internal_url_and_null(api_client) -> None:
    headers, path, _ = await _setup(api_client)
    internal = await api_client.patch(path, json={"url": "http://10.0.0.1/"}, headers=headers)
    null = await api_client.patch(path, json={"url": None}, headers=headers)
    assert (internal.status_code, null.status_code) == (422, 422)


async def test_rotate_returns_a_new_secret(api_client) -> None:
    headers, path, endpoint = await _setup(api_client)
    response = await api_client.post(f"{path}/rotate-secret", headers=headers)
    assert response.status_code == 200
    assert response.json()["signing_secret"] != endpoint["signing_secret"]


async def test_delete_unused_endpoint(api_client) -> None:
    headers, path, _ = await _setup(api_client)
    assert (await api_client.delete(path, headers=headers)).status_code == 204
    assert (await api_client.get("/v1/endpoints", headers=headers)).json() == []


async def test_delete_keeps_delivery_history(api_client) -> None:
    headers, path, _ = await _setup(api_client)
    await _ingest(api_client, headers, "history")
    assert (await api_client.delete(path, headers=headers)).status_code == 409
    listed = await api_client.get("/v1/deliveries", headers=headers)
    assert len(listed.json()["items"]) == 1


async def test_other_tenant_cannot_touch_endpoint(api_client) -> None:
    _, path, _ = await _setup(api_client)
    other = await create_tenant(api_client, name="other")
    headers = {"X-API-Key": other["api_key"]}
    responses = [
        await api_client.patch(path, json={"is_active": False}, headers=headers),
        await api_client.delete(path, headers=headers),
        await api_client.post(f"{path}/rotate-secret", headers=headers),
    ]
    assert [response.status_code for response in responses] == [404, 404, 404]
    assert (await api_client.get("/v1/endpoints", headers=headers)).json() == []
