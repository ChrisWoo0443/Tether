import socket

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import generate_signing_secret
from app.config import get_settings
from app.deps import get_current_tenant, get_session
from app.models import Endpoint, Tenant
from app.schemas import EndpointCreate, EndpointOut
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
    return EndpointOut(
        id=endpoint.id,
        tenant_id=endpoint.tenant_id,
        url=endpoint.url,
        signing_secret=endpoint.signing_secret,
        is_active=endpoint.is_active,
        max_attempts=endpoint.max_attempts,
        timeout_ms=endpoint.timeout_ms,
        created_at=endpoint.created_at,
    )
