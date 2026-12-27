-- Tether schema (PostgreSQL 16)
-- Canonical DDL. Alembic revision 001 applies this file.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS tenants (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name            TEXT NOT NULL,
    api_key_hash    TEXT NOT NULL UNIQUE,
    rate_limit_rps  INT NOT NULL DEFAULT 50 CHECK (rate_limit_rps > 0),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS endpoints (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    url             TEXT NOT NULL,
    signing_secret  TEXT NOT NULL,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    max_attempts    INT NOT NULL DEFAULT 5 CHECK (max_attempts >= 1),
    timeout_ms      INT NOT NULL DEFAULT 5000 CHECK (timeout_ms > 0),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_endpoints_tenant_id ON endpoints (tenant_id);

CREATE TABLE IF NOT EXISTS events (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         UUID NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    idempotency_key   TEXT NOT NULL,
    event_type        TEXT NOT NULL,
    payload           JSONB NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_events_tenant_created ON events (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS deliveries (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id          UUID NOT NULL REFERENCES events (id) ON DELETE CASCADE,
    endpoint_id       UUID NOT NULL REFERENCES endpoints (id) ON DELETE CASCADE,
    tenant_id         UUID NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    status            TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'in_flight', 'succeeded', 'dead_letter')),
    attempt_count     INT NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    max_attempts      INT NOT NULL DEFAULT 5 CHECK (max_attempts >= 1),
    next_attempt_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    locked_at         TIMESTAMPTZ,
    locked_by         TEXT,
    last_http_status  INT,
    last_error        TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_deliveries_tenant_created
    ON deliveries (tenant_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_deliveries_event_id ON deliveries (event_id);
CREATE INDEX IF NOT EXISTS idx_deliveries_endpoint_id ON deliveries (endpoint_id);

-- Workers claim due pending work with FOR UPDATE SKIP LOCKED.
CREATE INDEX IF NOT EXISTS idx_deliveries_claimable
    ON deliveries (next_attempt_at)
    WHERE status = 'pending';

-- Reaper finds abandoned in-flight locks.
CREATE INDEX IF NOT EXISTS idx_deliveries_stale_locks
    ON deliveries (locked_at)
    WHERE status = 'in_flight';

CREATE TABLE IF NOT EXISTS delivery_attempts (
    id                BIGSERIAL PRIMARY KEY,
    delivery_id       UUID NOT NULL REFERENCES deliveries (id) ON DELETE CASCADE,
    attempt_number    INT NOT NULL,
    http_status       INT,
    latency_ms        INT,
    response_snippet  TEXT,
    error             TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_delivery_attempts_delivery
    ON delivery_attempts (delivery_id, attempt_number);

CREATE TABLE IF NOT EXISTS delivery_timeline (
    id           BIGSERIAL PRIMARY KEY,
    delivery_id  UUID NOT NULL REFERENCES deliveries (id) ON DELETE CASCADE,
    kind         TEXT NOT NULL
                 CHECK (kind IN (
                     'queued', 'claimed', 'post_started', 'attempt_finished',
                     'retry_scheduled', 'succeeded', 'dead_letter', 'reaped', 'replayed'
                 )),
    occurred_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    detail       JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_delivery_timeline_delivery
    ON delivery_timeline (delivery_id, occurred_at, id);
