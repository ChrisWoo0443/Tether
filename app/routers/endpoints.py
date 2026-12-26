from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import generate_signing_secret
from app.deps import get_current_tenant, get_session
from app.models import Endpoint, Tenant
from app.schemas import EndpointCreate, EndpointOut

router = APIRouter(prefix="/v1/endpoints", tags=["endpoints"])


@router.post("", response_model=EndpointOut, status_code=status.HTTP_201_CREATED)
async def create_endpoint(
    body: EndpointCreate,
    session: AsyncSession = Depends(get_session),
    tenant: Tenant = Depends(get_current_tenant),
) -> EndpointOut:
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
