import pytest

from tests.conftest import create_endpoint, create_tenant, requires_infra

pytestmark = [pytest.mark.integration, requires_infra]


async def test_cors_allows_dashboard_origin(api_client) -> None:
    response = await api_client.options(
        "/v1/metrics",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "X-API-Key",
        },
    )
    assert response.status_code in {200, 204}
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"


async def test_healthz_ok(api_client) -> None:
    response = await api_client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["postgres"] is True
    assert body["redis"] is True


async def test_create_tenant_returns_api_key_once(api_client) -> None:
    created = await create_tenant(api_client, name="portfolio")
    assert created["api_key"].startswith("tether_")
    assert created["name"] == "portfolio"
    assert "api_key_hash" not in created


async def test_endpoints_require_api_key(api_client) -> None:
    response = await api_client.post(
        "/v1/endpoints",
        json={"url": "http://example.test/hook", "signing_secret": "abcdefgh"},
    )
    assert response.status_code == 401


async def test_event_ingest_fans_out_deliveries(api_client) -> None:
    tenant = await create_tenant(api_client)
    endpoint = await create_endpoint(api_client, tenant["api_key"], "http://example.test/hook")

    response = await api_client.post(
        "/v1/events",
        json={"event_type": "invoice.paid", "payload": {"amount": 42}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": "evt-1"},
    )
    assert response.status_code == 202
    body = response.json()
    assert body["duplicate"] is False
    assert len(body["delivery_ids"]) == 1

    listed = await api_client.get(
        "/v1/deliveries",
        headers={"X-API-Key": tenant["api_key"]},
        params={"endpoint_id": endpoint["id"], "status": "pending"},
    )
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == body["delivery_ids"][0]


async def test_duplicate_idempotency_key_returns_existing_event(api_client) -> None:
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], "http://example.test/hook")
    headers = {"X-API-Key": tenant["api_key"], "Idempotency-Key": "same-key"}
    payload = {"event_type": "order.created", "payload": {"n": 1}}

    first = await api_client.post("/v1/events", json=payload, headers=headers)
    second = await api_client.post("/v1/events", json=payload, headers=headers)

    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json()["duplicate"] is True
    assert second.json()["event_id"] == first.json()["event_id"]
    assert second.json()["delivery_ids"] == first.json()["delivery_ids"]


async def test_rate_limit_returns_429_with_retry_after(api_client) -> None:
    tenant = await create_tenant(api_client, rate_limit_rps=1)
    headers_base = {"X-API-Key": tenant["api_key"]}

    first = await api_client.post(
        "/v1/events",
        json={"event_type": "ping", "payload": {}},
        headers={**headers_base, "Idempotency-Key": "rl-1"},
    )
    second = await api_client.post(
        "/v1/events",
        json={"event_type": "ping", "payload": {}},
        headers={**headers_base, "Idempotency-Key": "rl-2"},
    )

    assert first.status_code == 202
    assert second.status_code == 429
    assert "Retry-After" in second.headers
    assert int(second.headers["Retry-After"]) >= 1


async def test_metrics_endpoints(api_client) -> None:
    tenant = await create_tenant(api_client)
    json_metrics = await api_client.get("/v1/metrics", headers={"X-API-Key": tenant["api_key"]})
    assert json_metrics.status_code == 200
    body = json_metrics.json()
    assert set(body) >= {"queue_depth", "in_flight", "dead_letter", "success_rate", "latency_ms"}

    prom = await api_client.get("/metrics")
    assert prom.status_code == 200
    assert "tether_queue_depth" in prom.text


async def test_delivery_cursor_pagination(api_client) -> None:
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], "http://example.test/hook")
    for i in range(3):
        response = await api_client.post(
            "/v1/events",
            json={"event_type": "page", "payload": {"i": i}},
            headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": f"page-{i}"},
        )
        assert response.status_code == 202

    first = await api_client.get(
        "/v1/deliveries",
        headers={"X-API-Key": tenant["api_key"]},
        params={"limit": 2},
    )
    assert first.status_code == 200
    page = first.json()
    assert len(page["items"]) == 2
    assert page["next_cursor"]

    second = await api_client.get(
        "/v1/deliveries",
        headers={"X-API-Key": tenant["api_key"]},
        params={"limit": 2, "cursor": page["next_cursor"]},
    )
    assert second.status_code == 200
    assert len(second.json()["items"]) == 1
    ids = {item["id"] for item in page["items"]} | {second.json()["items"][0]["id"]}
    assert len(ids) == 3
