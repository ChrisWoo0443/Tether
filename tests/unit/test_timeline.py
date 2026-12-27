from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from app.timeline import kind_view, reconstruct_steps


def test_kind_view_queued() -> None:
    assert kind_view("queued", {}) == (
        "postgres",
        "queue",
        "Stored and waiting for a worker to claim it.",
    )


def test_kind_view_attempt_finished_success() -> None:
    location, blocker, action = kind_view("attempt_finished", {"http_status": 200, "error": None})
    assert location == "destination"
    assert blocker == "none"
    assert action == "Endpoint responded, or the POST failed."


def test_kind_view_attempt_finished_failure() -> None:
    _, blocker, _ = kind_view("attempt_finished", {"http_status": 500, "error": "HTTP 500"})
    assert blocker == "destination"


def _attempt(
    number: int,
    created_at: datetime,
    *,
    error: str | None,
    latency_ms: int | None,
    http_status: int | None,
):
    return SimpleNamespace(
        attempt_number=number,
        created_at=created_at,
        error=error,
        latency_ms=latency_ms,
        http_status=http_status,
        response_snippet=None,
    )


def test_reconstruct_success_without_latency() -> None:
    created = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    delivery = SimpleNamespace(
        id=uuid4(),
        status="succeeded",
        created_at=created,
        updated_at=created + timedelta(seconds=2),
    )
    event = SimpleNamespace(id=uuid4(), event_type="order.created", created_at=created)
    attempts = [
        _attempt(1, created + timedelta(seconds=1), error=None, latency_ms=None, http_status=200)
    ]
    steps = reconstruct_steps(
        delivery=delivery, event=event, endpoint_url="http://example.test/hook", attempts=attempts
    )
    assert [step["kind"] for step in steps] == [
        "queued",
        "claimed",
        "post_started",
        "attempt_finished",
        "succeeded",
    ]
    assert all(step["inferred"] is True for step in steps)


def test_reconstruct_retry_then_success() -> None:
    created = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    delivery = SimpleNamespace(
        id=uuid4(),
        status="succeeded",
        created_at=created,
        updated_at=created + timedelta(seconds=20),
    )
    event = SimpleNamespace(id=uuid4(), event_type="order.created", created_at=created)
    attempts = [
        _attempt(
            1, created + timedelta(seconds=1), error="HTTP 500", latency_ms=10, http_status=500
        ),
        _attempt(2, created + timedelta(seconds=15), error=None, latency_ms=12, http_status=200),
    ]
    kinds = [
        step["kind"]
        for step in reconstruct_steps(
            delivery=delivery,
            event=event,
            endpoint_url="http://example.test/hook",
            attempts=attempts,
        )
    ]
    assert "retry_scheduled" in kinds
    assert kinds[-1] == "succeeded"


def test_reconstruct_replay_generation_does_not_retry_across_reset() -> None:
    created = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    delivery = SimpleNamespace(
        id=uuid4(),
        status="succeeded",
        created_at=created,
        updated_at=created + timedelta(seconds=40),
    )
    event = SimpleNamespace(id=uuid4(), event_type="order.created", created_at=created)
    attempts = [
        _attempt(
            1, created + timedelta(seconds=1), error="HTTP 500", latency_ms=10, http_status=500
        ),
        _attempt(
            2, created + timedelta(seconds=12), error="HTTP 500", latency_ms=10, http_status=500
        ),
        _attempt(1, created + timedelta(seconds=30), error=None, latency_ms=8, http_status=200),
    ]
    kinds = [
        step["kind"]
        for step in reconstruct_steps(
            delivery=delivery,
            event=event,
            endpoint_url="http://example.test/hook",
            attempts=attempts,
        )
    ]
    reset_at = kinds.index("replayed")
    assert kinds[reset_at - 1] == "dead_letter"
    assert kinds[reset_at - 2] != "retry_scheduled"
