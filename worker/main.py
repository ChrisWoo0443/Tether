import asyncio
import contextlib
import logging
import os
import signal
import socket
import uuid

import httpx

from app.config import get_settings
from app.db import dispose_db, get_sessionmaker, init_db
from worker.claim import claim_batch
from worker.deliver import process_delivery
from worker.reaper import reaper_loop

logger = logging.getLogger(__name__)


def make_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


async def run_worker() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    settings = get_settings()
    init_db(settings)
    sessionmaker = get_sessionmaker()
    worker_id = make_worker_id()
    stop = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    logger.info("worker %s starting", worker_id)
    in_flight: set[asyncio.Task[None]] = set()

    async with httpx.AsyncClient() as client:
        reaper_task = asyncio.create_task(
            reaper_loop(
                sessionmaker,
                stop,
                interval_seconds=settings.reaper_interval_seconds,
                stale_seconds=settings.stale_lock_seconds,
            )
        )
        try:
            while not stop.is_set():
                claimed = await claim_batch(
                    sessionmaker,
                    worker_id,
                    batch_size=settings.worker_batch_size,
                )
                if claimed:
                    logger.info("claimed %s deliveries", len(claimed))
                for item in claimed:
                    task = asyncio.create_task(
                        process_delivery(sessionmaker, client, item.id, settings)
                    )
                    in_flight.add(task)
                    task.add_done_callback(in_flight.discard)

                if not claimed:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(
                            stop.wait(),
                            timeout=settings.worker_poll_interval_seconds,
                        )
        finally:
            logger.info("shutdown requested; draining %s in-flight deliveries", len(in_flight))
            if in_flight:
                done, pending = await asyncio.wait(
                    in_flight,
                    timeout=settings.worker_shutdown_timeout_seconds,
                )
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                    logger.warning(
                        "cancelled %s deliveries after drain timeout; reaper will recover them",
                        len(pending),
                    )
                del done
            reaper_task.cancel()
            await asyncio.gather(reaper_task, return_exceptions=True)
            await dispose_db()
            logger.info("worker %s stopped", worker_id)


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
