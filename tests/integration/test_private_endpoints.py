import httpx
import pytest
from sqlalchemy import text

from app.config import Settings
from tests.conftest import create_endpoint, create_tenant, requires_infra
from worker import deliver
from worker.claim import claim_batch

pytestmark = [pytest.mark.integration, requires_infra]


async def _claim_one(api_client, sessionmaker, url: str):
    tenant = await create_tenant(api_client)
    await create_endpoint(api_client, tenant["api_key"], url)
    await api_client.post(
        "/v1/events",
        json={"event_type": "order.created", "payload": {}},
        headers={"X-API-Key": tenant["api_key"], "Idempotency-Key": "ssrf-1"},
    )
    return (await claim_batch(sessionmaker, "worker-guard"))[0]


async def test_internal_endpoint_url_is_rejected(api_client) -> None:
    tenant = await create_tenant(api_client)
    response = await api_client.post(
        "/v1/endpoints",
        json={"url": "http://169.254.169.254/latest/meta-data"},
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert response.status_code == 422


async def test_worker_does_not_send_to_internal_address(
    api_client, sessionmaker, receiver_server
) -> None:
    from receiver.main import _received

    claim = await _claim_one(api_client, sessionmaker, f"{receiver_server}/webhook")
    _received.clear()

    async with httpx.AsyncClient() as client:
        await deliver.process_delivery(
            sessionmaker, client, claim, Settings(private_endpoint_hosts="")
        )

    assert len(_received) == 0
    async with sessionmaker() as session:
        attempt = (
            await session.execute(
                text("SELECT error, response_snippet FROM delivery_attempts")
            )
        ).one()
    assert attempt.error.startswith("blocked")
    assert attempt.response_snippet is None


async def test_worker_connects_to_the_checked_address(
    api_client, sessionmaker, receiver_server, monkeypatch
) -> None:
    async def fake_resolve(url, allowed_hosts):
        return "127.0.0.1"

    monkeypatch.setattr(deliver, "resolve_public_address", fake_resolve)
    port = receiver_server.rsplit(":", 1)[1]
    claim = await _claim_one(api_client, sessionmaker, f"http://hooks.example.test:{port}/webhook")

    hooks = []

    async def record(request: httpx.Request) -> None:
        hooks.append((request.url.host, request.headers["host"], request.extensions))

    async with httpx.AsyncClient(event_hooks={"request": [record]}) as client:
        await deliver.process_delivery(sessionmaker, client, claim)

    url_host, host_header, extensions = hooks[0]
    assert url_host == "127.0.0.1"
    assert host_header == f"hooks.example.test:{port}"
    assert extensions["sni_hostname"] == "hooks.example.test"
    async with sessionmaker() as session:
        assert await session.scalar(text("SELECT status FROM deliveries")) == "succeeded"
