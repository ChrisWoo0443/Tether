from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import enforce_rate_limit, get_session
from app.models import Delivery, Endpoint, Event, Tenant
from app.schemas import EventAccepted, EventCreate
from app.timeline import record_timeline

router = APIRouter(prefix="/v1/events", tags=["events"])


@router.post("", response_model=EventAccepted)
async def ingest_event(
    body: EventCreate,
    response: Response,
    session: AsyncSession = Depends(get_session),
    tenant: Tenant = Depends(enforce_rate_limit),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> EventAccepted:
    if not idempotency_key or not idempotency_key.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing Idempotency-Key header",
        )
    key = idempotency_key.strip()
    if len(key) > 255:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key must be at most 255 characters",
        )

    insert_stmt = (
        insert(Event)
        .values(
            tenant_id=tenant.id,
            idempotency_key=key,
            event_type=body.event_type,
            payload=body.payload,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
        .returning(Event.id)
    )
    inserted_id = await session.scalar(insert_stmt)

    if inserted_id is None:
        existing = await session.scalar(
            select(Event).where(
                Event.tenant_id == tenant.id,
                Event.idempotency_key == key,
            )
        )
        if existing is None:
            await session.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotent insert raced and original event is not visible",
            )
        delivery_ids = list(
            await session.scalars(select(Delivery.id).where(Delivery.event_id == existing.id))
        )
        await session.commit()
        response.status_code = status.HTTP_200_OK
        return EventAccepted(
            event_id=existing.id,
            idempotency_key=key,
            duplicate=True,
            delivery_ids=delivery_ids,
        )

    endpoints = list(
        await session.scalars(
            select(Endpoint).where(
                Endpoint.tenant_id == tenant.id,
                Endpoint.is_active.is_(True),
            )
        )
    )
    delivery_ids: list[UUID] = []
    for endpoint in endpoints:
        delivery = Delivery(
            event_id=inserted_id,
            endpoint_id=endpoint.id,
            tenant_id=tenant.id,
            status="pending",
            attempt_count=0,
            max_attempts=endpoint.max_attempts,
        )
        session.add(delivery)
        await session.flush()
        await record_timeline(
            session,
            delivery.id,
            "queued",
            {"event_id": str(inserted_id), "endpoint_url": endpoint.url},
        )
        delivery_ids.append(delivery.id)

    await session.commit()
    response.status_code = status.HTTP_202_ACCEPTED
    return EventAccepted(
        event_id=inserted_id,
        idempotency_key=key,
        duplicate=False,
        delivery_ids=delivery_ids,
    )
