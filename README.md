# Tether

Fault-tolerant webhook ingestion and job queue engine. Tenants publish events over HTTP; Tether persists them, fans out deliveries, signs outbound POSTs, retries with exponential backoff, and parks exhausted work in a dead-letter queue.

This repository is a backend starter: FastAPI, PostgreSQL, Redis, and an async worker pool. It is meant to run locally with Docker Compose.

## Architecture

```mermaid
flowchart LR
    Client[Tenant client] -->|POST /v1/events| API[FastAPI API]
    API -->|token bucket| Redis[(Redis 7)]
    API -->|events + deliveries| PG[(PostgreSQL 16)]
    Worker[Worker pool] -->|SKIP LOCKED claim| PG
    Worker -->|HMAC-signed POST| Dest[Tenant endpoint]
    Reaper[Stale-lock reaper] -->|reset in_flight| PG
    Dest -.->|2xx / retry / DLQ| Worker
```

**Ingest path.** `POST /v1/events` authenticates `X-API-Key`, enforces a per-tenant Redis token bucket, and inserts the event with `ON CONFLICT (tenant_id, idempotency_key) DO NOTHING`. A new event returns `202` and fans out one `deliveries` row per active endpoint in the same transaction. A duplicate key returns `200` with the original `event_id`.

**Delivery path.** Workers claim up to 25 due rows with `FOR UPDATE SKIP LOCKED`, mark them `in_flight`, and POST a signed JSON envelope. Every attempt is written to `delivery_attempts`. Success marks `succeeded`. Failure increments `attempt_count` and either schedules `next_attempt_at = NOW() + min(5 * 2^attempt, 300) + jitter` or moves the row to `dead_letter`.

**Crash recovery.** A reaper runs every 30 seconds and returns `in_flight` rows whose `locked_at` is older than 60 seconds to `pending`. SIGTERM/SIGINT stops claiming and drains in-flight HTTP calls.

## Quickstart

```bash
docker compose up --build
```

Services:

| Service   | URL                     |
|-----------|-------------------------|
| API       | http://localhost:8000   |
| OpenAPI   | http://localhost:8000/docs |
| Receiver  | http://localhost:8081   |
| Postgres  | localhost:5432          |
| Redis     | localhost:6379          |

The mock receiver accepts `FAILURE_RATE`, `LATENCY_MS`, and `FAIL_STATUS`. You can also change them at runtime:

```bash
curl -X POST http://localhost:8081/config \
  -H 'Content-Type: application/json' \
  -d '{"failure_rate": 0.3, "latency_ms": 50, "fail_status": 500}'
```

### Local Python (without Compose for the app processes)

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env

# Postgres and Redis must already be reachable
alembic upgrade head
uvicorn app.main:app --reload --port 8000
python -m worker.main
```

## curl examples

Create a tenant (the API key is returned once; only the SHA-256 hash is stored):

```bash
TENANT=$(curl -s -X POST http://localhost:8000/v1/tenants \
  -H 'Content-Type: application/json' \
  -d '{"name":"acme","rate_limit_rps":50}')
API_KEY=$(echo "$TENANT" | python -c 'import json,sys; print(json.load(sys.stdin)["api_key"])')
```

Register the local mock receiver:

```bash
curl -s -X POST http://localhost:8000/v1/endpoints \
  -H "X-API-Key: $API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"url":"http://receiver:8081/webhook","signing_secret":"demo-secret","max_attempts":5,"timeout_ms":5000}'
```

Publish an event:

```bash
curl -s -X POST http://localhost:8000/v1/events \
  -H "X-API-Key: $API_KEY" \
  -H 'Idempotency-Key: order-1001' \
  -H 'Content-Type: application/json' \
  -d '{"event_type":"order.created","payload":{"order_id":"1001","total":42}}'
```

Replay the same key to see idempotent `200`:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://localhost:8000/v1/events \
  -H "X-API-Key: $API_KEY" \
  -H 'Idempotency-Key: order-1001' \
  -H 'Content-Type: application/json' \
  -d '{"event_type":"order.created","payload":{"order_id":"1001","total":42}}'
```

Inspect deliveries, attempts, metrics, and health:

```bash
curl -s "http://localhost:8000/v1/deliveries?status=succeeded" -H "X-API-Key: $API_KEY"
curl -s http://localhost:8000/v1/metrics -H "X-API-Key: $API_KEY"
curl -s http://localhost:8000/metrics
curl -s http://localhost:8000/healthz
```

Replay a dead-letter delivery:

```bash
curl -s -X POST http://localhost:8000/v1/deliveries/$DELIVERY_ID/replay \
  -H "X-API-Key: $API_KEY"
```

Outbound deliveries include:

- `X-Webhook-Id`: delivery UUID
- `X-Webhook-Signature`: `t=<unix_ts>,v1=<hmac_sha256(secret, "{ts}.{body}")>`

## Tests

Unit tests cover HMAC signing, backoff + jitter, and token-bucket logic. Integration tests cover idempotent ingest, concurrent duplicates, worker claim/retry/DLQ/replay, and stale-lock recovery. Integration tests skip automatically when Postgres or Redis is unreachable.

```bash
pip install -e ".[dev]"
pytest -q
ruff check .
```

## Load test

Install [k6](https://k6.io/docs/get-started/installation/), start the stack, then:

```bash
k6 run benchmarks/k6_load_test.js
# TARGET_RPS=100 DURATION=60s BASE_URL=http://localhost:8000 k6 run benchmarks/k6_load_test.js
```

The script creates a tenant and endpoint, then drives `POST /v1/events` at a constant arrival rate and prints events/sec plus p95/p99 ingest latency.

## Benchmarks

Fill this table after running k6 against your machine. Numbers are placeholders.

| Scenario              | Target RPS | Achieved events/sec | Ingest p95 | Ingest p99 | Notes        |
|-----------------------|------------|---------------------|------------|------------|--------------|
| Idle worker, 1 endpoint | 50       |                     |            |            |              |
| Sustained ingest      | 100        |                     |            |            |              |
| Burst + receiver 5% fail | 50      |                     |            |            |              |

## Schema

Canonical DDL lives in [`sql/schema.sql`](sql/schema.sql). Alembic revision `001_initial` applies the same file. Partial indexes:

- `idx_deliveries_claimable` on `(next_attempt_at) WHERE status = 'pending'`
- `idx_deliveries_stale_locks` on `(locked_at) WHERE status = 'in_flight'`

## Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `DATABASE_URL` | local Postgres | Async SQLAlchemy URL |
| `REDIS_URL` | local Redis | Token-bucket store |
| `TETHER_ADMIN_TOKEN` | unset | When set, `POST /v1/tenants` requires `X-Admin-Token` |
| `WORKER_BATCH_SIZE` | 25 | Claim batch size |
| `REAPER_INTERVAL_SECONDS` | 30 | Reaper period |
| `STALE_LOCK_SECONDS` | 60 | In-flight lock timeout |

## Layout

```
app/            FastAPI ingestion and management API
worker/         Claim loop, signed delivery, backoff, reaper
receiver/       Mock webhook target for demos and k6
sql/schema.sql  Canonical PostgreSQL schema
alembic/        Migration bootstrap
benchmarks/     k6 ingest load test
tests/          Unit and integration pytest suite
```
