import socket
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import generate_signing_secret
from app.config import get_settings
from app.deps import get_current_tenant, get_session
from app.models import Delivery, Endpoint, Tenant
from app.schemas import EndpointCreate, EndpointOut, EndpointSummary, EndpointUpdate
from app.url_guard import BlockedAddressError, resolve_public_address

router = APIRouter(prefix="/v1/endpoints", tags=["endpoints"])


async def _require_public_url(url: str) -> None:
    try:
        await resolve_public_address(url, get_settings().private_endpoint_host_list())
    except BlockedAddressError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except socket.gaierror:
        pass  # DNS may not be set up yet; the worker checks again before every send.


@router.post("", response_model=EndpointOut, status_code=status.HTTP_201_CREATED)
async def create_endpoint(
    body: EndpointCreate,
    session: AsyncSession = Depends(get_session),
    tenant: Tenant = Depends(get_current_tenant),
) -> EndpointOut:
    await _require_public_url(str(body.url))
    secret = body.signing_secret or generate_signing_secret()
    endpoint = Endpoint(
        tenant_id=tenant.id,
        url=str(body.url),
        signing_secret=secret,
        is_active=body.is_active,
        max_attempts=body.max_attempts,
        timeout_ms=body.timeout_ms,
    )
    session.add(endpoint)
    await session.commit()
    await session.refresh(endpoint)
    return EndpointOut.model_validate(endpoint)


async def _owned_endpoint(
    session: AsyncSession, tenant: Tenant, endpoint_id: UUID, *, lock: bool = False
) -> Endpoint:
    query = select(Endpoint).where(Endpoint.id == endpoint_id, Endpoint.tenant_id == tenant.id)
    if lock:
        query = query.with_for_update()
    endpoint = await session.scalar(query)
    if endpoint is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Endpoint not found")
    return endpoint


@router.get("", response_model=list[EndpointSummary])
async def list_endpoints(
    session: AsyncSession = Depends(get_session),
    tenant: Tenant = Depends(get_current_tenant),
) -> list[Endpoint]:
    query = select(Endpoint).where(Endpoint.tenant_id == tenant.id).order_by(Endpoint.created_at)
    return list(await session.scalars(query))


@router.patch("/{endpoint_id}", response_model=EndpointSummary)
async def update_endpoint(
    endpoint_id: UUID,
    body: EndpointUpdate,
    session: AsyncSession = Depends(get_session),
    tenant: Tenant = Depends(get_current_tenant),
) -> Endpoint:
    endpoint = await _owned_endpoint(session, tenant, endpoint_id)
    changes = body.model_dump(exclude_unset=True)
    if "url" in changes:
        changes["url"] = str(changes["url"])
        await _require_public_url(changes["url"])
    for field, value in changes.items():
        setattr(endpoint, field, value)
    await session.commit()
    return endpoint


@router.post("/{endpoint_id}/rotate-secret", response_model=EndpointOut)
async def rotate_secret(
    endpoint_id: UUID,
    session: AsyncSession = Depends(get_session),
    tenant: Tenant = Depends(get_current_tenant),
) -> Endpoint:
    endpoint = await _owned_endpoint(session, tenant, endpoint_id)
    endpoint.signing_secret = generate_signing_secret()
    await session.commit()
    return endpoint


@router.delete("/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_endpoint(
    endpoint_id: UUID,
    session: AsyncSession = Depends(get_session),
    tenant: Tenant = Depends(get_current_tenant),
) -> None:
    # The row lock stops an ingest from adding a delivery between the check and the delete.
    endpoint = await _owned_endpoint(session, tenant, endpoint_id, lock=True)
    used = await session.scalar(
        select(Delivery.id).where(Delivery.endpoint_id == endpoint.id).limit(1)
    )
    if used is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Endpoint has delivery history; disable it instead",
        )
    await session.delete(endpoint)
    await session.commit()
