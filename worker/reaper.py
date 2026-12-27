import asyncio
import contextlib
import logging
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.timeline import record_timeline

logger = logging.getLogger(__name__)

REAP_SQL = text(
    """
    UPDATE deliveries
    SET
        status = 'pending',
        locked_at = NULL,
        locked_by = NULL,
        next_attempt_at = NOW(),
        updated_at = NOW()
    WHERE status = 'in_flight'
      AND locked_at < NOW() - make_interval(secs => :stale_seconds)
    RETURNING id
    """
)


async def reap_stale_locks(
    sessionmaker: async_sessionmaker[AsyncSession],
    stale_seconds: int = 60,
) -> list[UUID]:
    async with sessionmaker() as session, session.begin():
        result = await session.execute(REAP_SQL, {"stale_seconds": stale_seconds})
        rows = result.mappings().all()
        for row in rows:
            await record_timeline(session, row["id"], "reaped", {})
    ids = [row["id"] for row in rows]
    if ids:
        logger.warning("reaped %s stale in-flight deliveries", len(ids))
    return ids


async def reaper_loop(
    sessionmaker: async_sessionmaker[AsyncSession],
    stop: asyncio.Event,
    *,
    interval_seconds: float = 30.0,
    stale_seconds: int = 60,
) -> None:
    while not stop.is_set():
        try:
            await reap_stale_locks(sessionmaker, stale_seconds=stale_seconds)
        except Exception:
            logger.exception("reaper iteration failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
