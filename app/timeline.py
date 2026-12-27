from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DeliveryTimeline

TIMELINE_KINDS: tuple[str, ...] = (
    "queued",
    "claimed",
    "post_started",
    "attempt_finished",
    "retry_scheduled",
    "succeeded",
    "dead_letter",
    "reaped",
    "replayed",
)

_KIND_VIEW: dict[str, tuple[str, str, str]] = {
    "queued": ("postgres", "queue", "Stored and waiting for a worker to claim it."),
    "claimed": ("worker", "worker_lock", "A worker locked the delivery."),
    "post_started": (
        "destination",
        "destination",
        "Worker POSTed the signed payload to the endpoint.",
    ),
    "attempt_finished": (
        "destination",
        "none",
        "Endpoint responded, or the POST failed.",
    ),
    "retry_scheduled": (
        "postgres",
        "backoff",
        "Tether parked the delivery until the next attempt time.",
    ),
    "succeeded": ("postgres", "none", "Delivery marked succeeded."),
    "dead_letter": (
        "postgres",
        "dead_letter",
        "Attempts exhausted; delivery parked in dead letter.",
    ),
    "reaped": (
        "worker",
        "queue",
        "Reaper found a stale lock and returned the delivery to the queue.",
    ),
    "replayed": (
        "api",
        "queue",
        "Operator replayed the dead-letter delivery back to pending.",
    ),
}


def _attempt_failed(detail: dict[str, Any]) -> bool:
    if detail.get("error"):
        return True
    status = detail.get("http_status")
    return not isinstance(status, int) or not (200 <= status < 300)


def kind_view(kind: str, detail: dict) -> tuple[str, str, str]:
    location, blocker, action = _KIND_VIEW[kind]
    if kind == "attempt_finished" and _attempt_failed(detail):
        blocker = "destination"
    return location, blocker, action


async def record_timeline(
    session: AsyncSession,
    delivery_id: UUID,
    kind: str,
    detail: dict | None = None,
) -> None:
    session.add(
        DeliveryTimeline(
            delivery_id=delivery_id,
            kind=kind,
            detail=detail or {},
        )
    )
    await session.flush()


def _claim_time(attempt: Any) -> datetime:
    created_at = attempt.created_at
    latency_ms = getattr(attempt, "latency_ms", None)
    if latency_ms is None:
        return created_at
    return created_at - timedelta(milliseconds=latency_ms)


def _attempt_detail(attempt: Any) -> dict[str, Any]:
    return {
        "attempt_number": attempt.attempt_number,
        "http_status": attempt.http_status,
        "latency_ms": attempt.latency_ms,
        "error": attempt.error,
        "response_snippet": getattr(attempt, "response_snippet", None),
    }


def _step(kind: str, occurred_at: datetime, detail: dict[str, Any]) -> dict[str, Any]:
    location, blocker, action = kind_view(kind, detail)
    return {
        "kind": kind,
        "occurred_at": occurred_at,
        "inferred": True,
        "location": location,
        "blocker": blocker,
        "action": action,
        "detail": detail,
    }


def _generations(attempts: list) -> list[list]:
    ordered = sorted(
        attempts,
        key=lambda item: (item.created_at, getattr(item, "id", 0)),
    )
    generations: list[list] = []
    current: list = []
    previous_number: int | None = None
    for attempt in ordered:
        if current and previous_number is not None and attempt.attempt_number <= previous_number:
            generations.append(current)
            current = []
        current.append(attempt)
        previous_number = attempt.attempt_number
    if current:
        generations.append(current)
    return generations


def reconstruct_steps(
    *,
    delivery: Any,
    event: Any,
    endpoint_url: str,
    attempts: list,
) -> list[dict]:
    steps = [
        _step(
            "queued",
            delivery.created_at,
            {"event_id": str(event.id), "endpoint_url": endpoint_url},
        )
    ]
    generations = _generations(attempts)
    for index, generation in enumerate(generations):
        for attempt_index, attempt in enumerate(generation):
            claimed_at = _claim_time(attempt)
            steps.append(_step("claimed", claimed_at, {"endpoint_url": endpoint_url}))
            steps.append(
                _step(
                    "post_started",
                    claimed_at,
                    {
                        "attempt_number": attempt.attempt_number,
                        "endpoint_url": endpoint_url,
                    },
                )
            )
            detail = _attempt_detail(attempt)
            steps.append(_step("attempt_finished", attempt.created_at, detail))
            failed = _attempt_failed(detail)
            last_in_generation = attempt_index == len(generation) - 1
            if failed and not last_in_generation:
                next_attempt = generation[attempt_index + 1]
                steps.append(
                    _step(
                        "retry_scheduled",
                        attempt.created_at,
                        {
                            "attempt_number": attempt.attempt_number,
                            "next_attempt_at": _claim_time(next_attempt).isoformat(),
                        },
                    )
                )
        if index < len(generations) - 1:
            last_attempt = generation[-1]
            next_generation = generations[index + 1]
            steps.append(_step("dead_letter", last_attempt.created_at, {}))
            steps.append(_step("replayed", _claim_time(next_generation[0]), {}))
    terminal = "succeeded" if delivery.status == "succeeded" else "dead_letter"
    steps.append(_step(terminal, delivery.updated_at, {}))
    return steps
