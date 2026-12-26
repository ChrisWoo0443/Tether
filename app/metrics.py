from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Gauge, generate_latest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas import LatencySummary, MetricsSummary

REGISTRY = CollectorRegistry()
QUEUE_DEPTH = Gauge("tether_queue_depth", "Pending deliveries", registry=REGISTRY)
IN_FLIGHT = Gauge("tether_in_flight", "In-flight deliveries", registry=REGISTRY)
DEAD_LETTER = Gauge("tether_dead_letter", "Dead-letter deliveries", registry=REGISTRY)
SUCCEEDED = Gauge("tether_succeeded", "Succeeded deliveries", registry=REGISTRY)
SUCCESS_RATE = Gauge("tether_success_rate", "Succeeded / terminal deliveries", registry=REGISTRY)
LATENCY_P50 = Gauge("tether_latency_p50_ms", "Delivery attempt p50 latency", registry=REGISTRY)
LATENCY_P95 = Gauge("tether_latency_p95_ms", "Delivery attempt p95 latency", registry=REGISTRY)
LATENCY_P99 = Gauge("tether_latency_p99_ms", "Delivery attempt p99 latency", registry=REGISTRY)

_SUMMARY_SQL = text(
    """
    SELECT
        COUNT(*) FILTER (WHERE status = 'pending') AS queue_depth,
        COUNT(*) FILTER (WHERE status = 'in_flight') AS in_flight,
        COUNT(*) FILTER (WHERE status = 'dead_letter') AS dead_letter,
        COUNT(*) FILTER (WHERE status = 'succeeded') AS succeeded
    FROM deliveries
    WHERE (:tenant_id)::uuid IS NULL OR tenant_id = (:tenant_id)::uuid
    """
)

_LATENCY_SQL = text(
    """
    SELECT
        percentile_cont(0.50) WITHIN GROUP (ORDER BY a.latency_ms) AS p50,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY a.latency_ms) AS p95,
        percentile_cont(0.99) WITHIN GROUP (ORDER BY a.latency_ms) AS p99
    FROM delivery_attempts a
    JOIN deliveries d ON d.id = a.delivery_id
    WHERE a.latency_ms IS NOT NULL
      AND ((:tenant_id)::uuid IS NULL OR d.tenant_id = (:tenant_id)::uuid)
    """
)


async def collect_metrics(session: AsyncSession, tenant_id: str | None = None) -> MetricsSummary:
    counts = (await session.execute(_SUMMARY_SQL, {"tenant_id": tenant_id})).mappings().one()
    latency = (await session.execute(_LATENCY_SQL, {"tenant_id": tenant_id})).mappings().one()

    succeeded = int(counts["succeeded"] or 0)
    dead_letter = int(counts["dead_letter"] or 0)
    terminal = succeeded + dead_letter
    success_rate = (succeeded / terminal) if terminal else None

    return MetricsSummary(
        queue_depth=int(counts["queue_depth"] or 0),
        in_flight=int(counts["in_flight"] or 0),
        dead_letter=dead_letter,
        succeeded=succeeded,
        success_rate=success_rate,
        latency_ms=LatencySummary(
            p50=_as_float(latency["p50"]),
            p95=_as_float(latency["p95"]),
            p99=_as_float(latency["p99"]),
        ),
    )


def render_prometheus(summary: MetricsSummary) -> tuple[bytes, str]:
    QUEUE_DEPTH.set(summary.queue_depth)
    IN_FLIGHT.set(summary.in_flight)
    DEAD_LETTER.set(summary.dead_letter)
    SUCCEEDED.set(summary.succeeded)
    SUCCESS_RATE.set(summary.success_rate or 0.0)
    LATENCY_P50.set(summary.latency_ms.p50 or 0.0)
    LATENCY_P95.set(summary.latency_ms.p95 or 0.0)
    LATENCY_P99.set(summary.latency_ms.p99 or 0.0)
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST


def _as_float(value: object) -> float | None:
    if value is None:
        return None
    return float(value)
