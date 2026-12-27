from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.timeline import record_timeline

CLAIM_SQL = text(
    """
    WITH picked AS (
        SELECT id
        FROM deliveries
        WHERE status = 'pending'
          AND next_attempt_at <= NOW()
        ORDER BY next_attempt_at
        LIMIT :batch_size
        FOR UPDATE SKIP LOCKED
    )
    UPDATE deliveries AS d
    SET
        status = 'in_flight',
        locked_at = NOW(),
        locked_by = :worker_id,
        updated_at = NOW()
    FROM picked
    WHERE d.id = picked.id
    RETURNING
        d.id,
        d.event_id,
        d.endpoint_id,
        d.tenant_id,
        d.attempt_count,
        d.max_attempts,
        d.locked_at
    """
)

LOAD_SQL = text(
    """
    SELECT
        d.id AS delivery_id,
        d.event_id,
        d.endpoint_id,
        d.tenant_id,
        d.attempt_count,
        d.max_attempts,
        e.event_type,
        e.payload,
        e.created_at AS event_created_at,
        ep.url,
        ep.signing_secret,
        ep.timeout_ms
    FROM deliveries d
    JOIN events e ON e.id = d.event_id
    JOIN endpoints ep ON ep.id = d.endpoint_id
    WHERE d.id = :delivery_id
      AND d.status = 'in_flight'
      AND d.locked_at = :locked_at
    """
)


@dataclass(frozen=True)
class ClaimedDelivery:
    id: UUID
    event_id: UUID
    endpoint_id: UUID
    tenant_id: UUID
    attempt_count: int
    max_attempts: int
    locked_at: datetime


@dataclass(frozen=True)
class DeliveryJob:
    delivery_id: UUID
    event_id: UUID
    endpoint_id: UUID
    tenant_id: UUID
    attempt_count: int
    max_attempts: int
    event_type: str
    payload: dict[str, Any]
    event_created_at: datetime
    url: str
    signing_secret: str
    timeout_ms: int


async def claim_batch(
    sessionmaker: async_sessionmaker[AsyncSession],
    worker_id: str,
    batch_size: int = 25,
) -> list[ClaimedDelivery]:
    async with sessionmaker() as session, session.begin():
        result = await session.execute(
            CLAIM_SQL,
            {"batch_size": batch_size, "worker_id": worker_id},
        )
        rows = result.mappings().all()
        for row in rows:
            await record_timeline(
                session,
                row["id"],
                "claimed",
                {"worker_id": worker_id},
            )
    return [
        ClaimedDelivery(
            id=row["id"],
            event_id=row["event_id"],
            endpoint_id=row["endpoint_id"],
            tenant_id=row["tenant_id"],
            attempt_count=row["attempt_count"],
            max_attempts=row["max_attempts"],
            locked_at=row["locked_at"],
        )
        for row in rows
    ]


async def load_job(
    sessionmaker: async_sessionmaker[AsyncSession],
    claim: ClaimedDelivery,
) -> DeliveryJob | None:
    async with sessionmaker() as session:
        row = (
            await session.execute(
                LOAD_SQL, {"delivery_id": claim.id, "locked_at": claim.locked_at}
            )
        ).mappings().first()
    if row is None:
        return None
    payload = row["payload"]
    if not isinstance(payload, dict):
        payload = {"value": payload}
    return DeliveryJob(
        delivery_id=row["delivery_id"],
        event_id=row["event_id"],
        endpoint_id=row["endpoint_id"],
        tenant_id=row["tenant_id"],
        attempt_count=row["attempt_count"],
        max_attempts=row["max_attempts"],
        event_type=row["event_type"],
        payload=payload,
        event_created_at=row["event_created_at"],
        url=row["url"],
        signing_secret=row["signing_secret"],
        timeout_ms=row["timeout_ms"],
    )
