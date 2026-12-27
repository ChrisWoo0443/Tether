import hashlib
import secrets

from fastapi import Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Tenant

API_KEY_PREFIX = "tether_"


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def generate_api_key() -> str:
    return f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"


def generate_signing_secret() -> str:
    return secrets.token_urlsafe(32)


async def authenticate_api_key(session: AsyncSession, api_key: str | None) -> Tenant:
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-API-Key header",
        )
    tenant = await session.scalar(
        select(Tenant).where(Tenant.api_key_hash == hash_api_key(api_key))
    )
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )
    return tenant


def require_admin_token(x_admin_token: str | None = Header(default=None)) -> None:
    expected = get_settings().tether_admin_token
    if expected and x_admin_token != expected:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Admin-Token",
        )
