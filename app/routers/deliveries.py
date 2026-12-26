from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import get_current_tenant, get_session
from app.models import Delivery, DeliveryAttempt, Tenant
from app.pagination import decode_cursor, encode_cursor
from app.schemas import AttemptOut, DeliveryList, DeliveryOut, DeliveryStatus, ReplayOut

router = APIRouter(prefix="/v1/deliveries", tags=["deliveries"])


def _to_delivery_out(row: Delivery) -> DeliveryOut:
    return DeliveryOut(
        id=row.id,
        event_id=row.event_id,
        endpoint_id=row.endpoint_id,
        tenant_id=row.tenant_id,
        status=row.status,  # type: ignore[arg-type]
        attempt_count=row.attempt_count,
        max_attempts=row.max_attempts,
        next_attempt_at=row.next_attempt_at,
        locked_at=row.locked_at,
        locked_by=row.locked_by,
        last_http_status=row.last_http_status,
        last_error=row.last_error,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.get("", response_model=DeliveryList)
async def list_deliveries(
    session: AsyncSession = Depends(get_session),
    tenant: Tenant = Depends(get_current_tenant),
    status_filter: Annotated[DeliveryStatus | None, Query(alias="status")] = None,
    endpoint_id: UUID | None = None,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> DeliveryList:
    stmt = select(Delivery).where(Delivery.tenant_id == tenant.id)
    if status_filter is not None:
        stmt = stmt.where(Delivery.status == status_filter)
    if endpoint_id is not None:
        stmt = stmt.where(Delivery.endpoint_id == endpoint_id)
    if cursor:
        try:
            created_at, item_id = decode_cursor(cursor)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid cursor",
            ) from exc
        stmt = stmt.where(
            or_(
                Delivery.created_at < created_at,
                and_(Delivery.created_at == created_at, Delivery.id < item_id),
            )
        )

    stmt = stmt.order_by(Delivery.created_at.desc(), Delivery.id.desc()).limit(limit + 1)
    rows = list(await session.scalars(stmt))
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = encode_cursor(last.created_at, last.id)
        rows = rows[:limit]
    return DeliveryList(items=[_to_delivery_out(row) for row in rows], next_cursor=next_cursor)


@router.get("/{delivery_id}/attempts", response_model=list[AttemptOut])
async def list_attempts(
    delivery_id: UUID,
    session: AsyncSession = Depends(get_session),
    tenant: Tenant = Depends(get_current_tenant),
) -> list[AttemptOut]:
    delivery = await session.scalar(
        select(Delivery).where(Delivery.id == delivery_id, Delivery.tenant_id == tenant.id)
    )
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Delivery not found")

    attempts = list(
        await session.scalars(
            select(DeliveryAttempt)
            .where(DeliveryAttempt.delivery_id == delivery_id)
            .order_by(DeliveryAttempt.attempt_number.asc(), DeliveryAttempt.id.asc())
        )
    )
    return [
        AttemptOut(
            id=attempt.id,
            delivery_id=attempt.delivery_id,
            attempt_number=attempt.attempt_number,
            http_status=attempt.http_status,
            latency_ms=attempt.latency_ms,
            response_snippet=attempt.response_snippet,
            error=attempt.error,
            created_at=attempt.created_at,
        )
        for attempt in attempts
    ]


@router.post("/{delivery_id}/replay", response_model=ReplayOut)
async def replay_delivery(
    delivery_id: UUID,
    session: AsyncSession = Depends(get_session),
    tenant: Tenant = Depends(get_current_tenant),
) -> ReplayOut:
    delivery = await session.scalar(
        select(Delivery)
        .where(Delivery.id == delivery_id, Delivery.tenant_id == tenant.id)
        .with_for_update()
    )
    if delivery is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Delivery not found")
    if delivery.status != "dead_letter":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only dead_letter deliveries can be replayed",
        )

    now = datetime.now(UTC)
    delivery.status = "pending"
    delivery.attempt_count = 0
    delivery.next_attempt_at = now
    delivery.locked_at = None
    delivery.locked_by = None
    delivery.last_error = None
    delivery.updated_at = now
    await session.commit()
    await session.refresh(delivery)
    return ReplayOut(
        id=delivery.id,
        status=delivery.status,  # type: ignore[arg-type]
        attempt_count=delivery.attempt_count,
        next_attempt_at=delivery.next_attempt_at,
    )
