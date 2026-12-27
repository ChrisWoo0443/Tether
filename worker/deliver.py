import asyncio
import json
import logging
import time
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.backoff import compute_backoff_seconds
from app.config import Settings, get_settings
from app.signing import sign_payload
from app.timeline import record_timeline
from app.url_guard import BlockedAddressError, resolve_public_address
from worker.claim import ClaimedDelivery, DeliveryJob, load_job

logger = logging.getLogger(__name__)

RECORD_ATTEMPT_SQL = text(
    """
    INSERT INTO delivery_attempts (
        delivery_id, attempt_number, http_status, latency_ms, response_snippet, error
    ) VALUES (
        :delivery_id, :attempt_number, :http_status, :latency_ms, :response_snippet, :error
    )
    """
)

MARK_SUCCESS_SQL = text(
    """
    UPDATE deliveries
    SET
        status = 'succeeded',
        attempt_count = :attempt_count,
        last_http_status = :http_status,
        last_error = NULL,
        locked_at = NULL,
        locked_by = NULL,
        updated_at = NOW()
    WHERE id = :delivery_id AND status = 'in_flight' AND locked_at = :locked_at
    """
)

MARK_RETRY_SQL = text(
    """
    UPDATE deliveries
    SET
        status = 'pending',
        attempt_count = :attempt_count,
        next_attempt_at = :next_attempt_at,
        last_http_status = :http_status,
        last_error = :error,
        locked_at = NULL,
        locked_by = NULL,
        updated_at = NOW()
    WHERE id = :delivery_id AND status = 'in_flight' AND locked_at = :locked_at
    """
)

MARK_DEAD_SQL = text(
    """
    UPDATE deliveries
    SET
        status = 'dead_letter',
        attempt_count = :attempt_count,
        last_http_status = :http_status,
        last_error = :error,
        locked_at = NULL,
        locked_by = NULL,
        updated_at = NOW()
    WHERE id = :delivery_id AND status = 'in_flight' AND locked_at = :locked_at
    """
)


def build_webhook_body(job: DeliveryJob) -> bytes:
    envelope = {
        "id": str(job.event_id),
        "type": job.event_type,
        "created_at": job.event_created_at.isoformat(),
        "data": job.payload,
    }
    return json.dumps(envelope, separators=(",", ":"), default=str).encode("utf-8")


async def process_delivery(
    sessionmaker: async_sessionmaker[AsyncSession],
    client: httpx.AsyncClient,
    claim: ClaimedDelivery,
    settings: Settings | None = None,
) -> None:
    cfg = settings or get_settings()
    job = await load_job(sessionmaker, claim)
    if job is None:
        return

    body = build_webhook_body(job)
    timestamp = int(time.time())
    signature = sign_payload(job.signing_secret, timestamp, body)
    headers = {
        "Content-Type": "application/json",
        "User-Agent": cfg.http_user_agent,
        "X-Webhook-Id": str(job.delivery_id),
        "X-Webhook-Signature": signature,
        "X-Webhook-Timestamp": str(timestamp),
        "X-Webhook-Event-Type": job.event_type,
    }

    timeout = httpx.Timeout(job.timeout_ms / 1000.0)
    attempt_number = job.attempt_count + 1
    async with sessionmaker() as session, session.begin():
        await record_timeline(
            session,
            job.delivery_id,
            "post_started",
            {"attempt_number": attempt_number, "endpoint_url": job.url},
        )
    started = time.perf_counter()
    http_status: int | None = None
    snippet: str | None = None
    error: str | None = None

    try:
        # httpx timeouts are per read/write; this caps the whole request below the stale lock age.
        async with asyncio.timeout(job.timeout_ms / 1000.0):
            url = httpx.URL(job.url)
            extensions = {}
            address = await resolve_public_address(job.url, cfg.private_endpoint_host_list())
            if address is not None:
                # Connect to the address just checked, so DNS cannot change in between.
                headers["Host"] = url.netloc.decode("ascii")
                extensions["sni_hostname"] = url.raw_host.decode("ascii")
                url = url.copy_with(host=address)
            response = await client.post(
                url, content=body, headers=headers, timeout=timeout, extensions=extensions
            )
        http_status = response.status_code
        snippet = response.text[: cfg.response_snippet_bytes]
        if not (200 <= response.status_code < 300):
            error = f"HTTP {response.status_code}"
    except BlockedAddressError as exc:
        error = f"blocked: {exc}"
    except TimeoutError:
        error = f"timeout: exceeded {job.timeout_ms} ms"
    except httpx.TimeoutException as exc:
        error = f"timeout: {exc}"
    except httpx.HTTPError as exc:
        error = f"http_error: {exc}"
    except Exception as exc:  # noqa: BLE001 — worker must record unexpected send failures
        error = f"error: {exc}"

    latency_ms = int((time.perf_counter() - started) * 1000)
    succeeded = error is None and http_status is not None and 200 <= http_status < 300

    async with sessionmaker() as session, session.begin():
        await session.execute(
            RECORD_ATTEMPT_SQL,
            {
                "delivery_id": job.delivery_id,
                "attempt_number": attempt_number,
                "http_status": http_status,
                "latency_ms": latency_ms,
                "response_snippet": snippet,
                "error": error,
            },
        )
        await record_timeline(
            session,
            job.delivery_id,
            "attempt_finished",
            {
                "attempt_number": attempt_number,
                "http_status": http_status,
                "latency_ms": latency_ms,
                "error": error,
                "response_snippet": snippet,
            },
        )
        outcome = {
            "delivery_id": job.delivery_id,
            "locked_at": claim.locked_at,
            "attempt_count": attempt_number,
            "http_status": http_status,
        }
        if succeeded:
            result = await session.execute(MARK_SUCCESS_SQL, outcome)
            kind, detail = "succeeded", {}
        elif attempt_number >= job.max_attempts:
            result = await session.execute(MARK_DEAD_SQL, {**outcome, "error": error})
            kind = "dead_letter"
            detail = {"attempt_number": attempt_number, "http_status": http_status, "error": error}
        else:
            delay = compute_backoff_seconds(
                attempt_number,
                max_jitter_seconds=cfg.backoff_jitter_seconds,
            )
            next_attempt_at = datetime.now(UTC) + timedelta(seconds=delay)
            result = await session.execute(
                MARK_RETRY_SQL,
                {**outcome, "next_attempt_at": next_attempt_at, "error": error},
            )
            kind = "retry_scheduled"
            detail = {
                "next_attempt_at": next_attempt_at.isoformat(),
                "attempt_number": attempt_number,
            }

        if result.rowcount:
            await record_timeline(session, job.delivery_id, kind, detail)
        else:
            logger.warning("lost lock on delivery %s; result not applied", job.delivery_id)
