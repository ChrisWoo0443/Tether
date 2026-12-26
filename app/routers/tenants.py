from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import generate_api_key, hash_api_key, require_admin_token
from app.deps import get_session
from app.models import Tenant
from app.schemas import TenantCreate, TenantCreated

router = APIRouter(prefix="/v1/tenants", tags=["tenants"])


@router.post("", response_model=TenantCreated, status_code=status.HTTP_201_CREATED)
async def create_tenant(
    body: TenantCreate,
    session: AsyncSession = Depends(get_session),
    _: None = Depends(require_admin_token),
) -> TenantCreated:
    api_key = generate_api_key()
    tenant = Tenant(
        name=body.name,
        api_key_hash=hash_api_key(api_key),
        rate_limit_rps=body.rate_limit_rps,
    )
    session.add(tenant)
    await session.commit()
    await session.refresh(tenant)
    return TenantCreated(
        id=tenant.id,
        name=tenant.name,
        api_key=api_key,
        rate_limit_rps=tenant.rate_limit_rps,
        created_at=tenant.created_at,
    )
