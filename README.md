# Tether

Fault-tolerant webhook ingestion and job queue engine. Tenants publish events over HTTP; Tether persists them, fans out deliveries, signs outbound POSTs, retries with exponential backoff, and parks exhausted work in a dead-letter queue.

This repository is a backend + dashboard starter: FastAPI, PostgreSQL, Redis, an async worker pool, and a React operations UI. It is meant to run locally with Docker Compose.

## Architecture

```mermaid
flowchart LR
    Client[Tenant client] -->|POST /v1/events| API[FastAPI API]
    Dash[React dashboard] -->|X-API-Key| API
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
| Dashboard | http://localhost:3000   |
| API       | http://localhost:8000   |
| OpenAPI   | http://localhost:8000/docs |
| Receiver  | http://localhost:8081   |
| Postgres  | localhost:5432          |
| Redis     | localhost:6379          |

The dashboard container proxies `/v1`, `/healthz`, and `/metrics` to the API. When bootstrapping a tenant from the Compose dashboard, keep the receiver URL at `http://receiver:8081/webhook` so the worker can reach the mock receiver on the Compose network.

The mock receiver accepts `FAILURE_RATE`, `LATENCY_MS`, and `FAIL_STATUS`. You can also change them at runtime:

```bash
curl -X POST http://localhost:8081/config \
  -H 'Content-Type: application/json' \
  -d '{"failure_rate": 0.3, "latency_ms": 50, "fail_status": 500}'
```

### Local Python + Vite (without Compose for the app processes)

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env

# Postgres and Redis must already be reachable
alembic upgrade head
uvicorn app.main:app --reload --port 8000
python -m worker.main
uvicorn receiver.main:app --port 8081
```

In another terminal:

```bash
cd dashboard
npm install
npm run dev
```

Open http://localhost:5173. The Vite dev server proxies API routes to `http://127.0.0.1:8000`. FastAPI CORS allows the Vite origins (`localhost:5173`) and the Compose dashboard (`localhost:3000`).

Dashboard workflow:

1. Click **Bootstrap local tenant** (or paste an existing API key).
2. Watch live metrics cards; toggle auto-refresh.
3. Filter and page the deliveries table.
4. Click a row to inspect every attempt.
5. Click a finished delivery, then **Step through** to walk queued, claim, POST, retries, and the terminal state.
6. Use **Send new event** / **Replay same key** to demo ingest and idempotency.
7. Replay a `dead_letter` delivery from the table or inspector.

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

Unit tests cover HMAC signing, backoff + jitter, and token-bucket logic. Integration tests cover CORS, idempotent ingest, concurrent duplicates, worker claim/retry/DLQ/replay, and stale-lock recovery. Integration tests skip automatically when Postgres or Redis is unreachable.

```bash
pip install -e ".[dev]"
pytest -q
ruff check .
cd dashboard && npm install && npm run typecheck && npm run build
```

## Load test

Install [k6](https://k6.io/docs/get-started/installation/), start the API, then:

```bash
TARGET_RPS=150 DURATION=30s k6 run benchmarks/k6_load_test.js
```

The script creates a tenant and endpoint, then drives `POST /v1/events` at a constant arrival rate and prints events/sec plus p50/p95/p99 ingest latency.

The Python suite exercises ingest, end-to-end delivery, 10% receiver failures, idempotency, and worker crash recovery. It expects the API and mock receiver to already be running, and it spawns worker processes itself:

```bash
python benchmarks/run_benchmarks.py
# writes benchmarks/results.json
```

## Benchmarks

Measured on 2026-12-26 against a live local stack: FastAPI API, 2 async workers, mock receiver, PostgreSQL 16.16, and Redis 7.0.15. The VM had 4 Intel Xeon vCPUs and 15 GiB RAM. Docker was not available, so the processes ran directly on the host (Python 3.12.3, k6 v0.57.0). Tables were truncated before each headline run.

### Sustained ingestion (`POST /v1/events`)

k6 constant-arrival, 150 target RPS, 30s, API + Redis rate limit + Postgres transactional fan-out to 1 endpoint, no worker drain during the run:

| Metric | Value |
|--------|-------|
| Achieved throughput | **149.96 events/sec** |
| Fail rate | 0 |
| p50 API latency | **7.63 ms** |
| p95 API latency | **15.49 ms** |
| p99 API latency | **26.52 ms** |

Reproduce:

```bash
# truncate for a clean run, then:
TARGET_RPS=150 DURATION=30s PREALLOCATED_VUS=50 MAX_VUS=120 k6 run benchmarks/k6_load_test.js
```

Closed-loop Python ingest with 32 concurrent clients, 2 workers draining the queue, 20s (`benchmarks/run_benchmarks.py`):

| Metric | Value |
|--------|-------|
| Accepted events | 3098 / 0 failed |
| Throughput | **153.78 events/sec** |
| p50 / p95 / p99 | 200.09 / 301.73 / 372.30 ms |

Closed-loop latency is higher because 32 clients keep the API busy; use the k6 open-loop numbers for per-request latency at a fixed arrival rate.

A 200 RPS k6 probe on a warm database still completed with 0 failures but p95 rose above 1s, so ~150 events/sec is the sustained rate reported here.

### End-to-end delivery

200 events, 1 endpoint, 2 workers, mock receiver with 0 injected latency:

| Metric | Value |
|--------|-------|
| Succeeded | **200 / 200** (0 dead-letter) |
| Wall time | 1.675 s |
| Delivery throughput | **119.41 deliveries/sec** |
| Attempt latency p50 / p95 / p99 | **67.5 / 232.6 / 297.4 ms** |

Same batch with the receiver injecting **10% transient HTTP 500s**:

| Metric | Value |
|--------|-------|
| Succeeded | **200 / 200** (0 dead-letter) |
| Attempts | 229 (29 retries) |
| Wall time | 32.692 s |
| Delivery throughput | 6.12 deliveries/sec |
| Attempt latency p50 / p95 / p99 | 42.0 / 121.4 / 153.2 ms |

Retry throughput drops because the first backoff is `min(5 * 2^attempt, 300) + jitter` seconds (about 10s after the first failure). Attempt latency itself stays low; the wall clock is dominated by scheduled retries.

### Idempotency concurrency

64 concurrent `POST /v1/events` with the same `Idempotency-Key`:

| Check | Result |
|-------|--------|
| `202 Accepted` | 1 |
| `200 OK` duplicate | 63 |
| Unique events | **1** |
| Unique deliveries | **1** |
| Duplicates | **0** |

### Worker crash recovery (chaos)

40 events, receiver latency 150 ms so work was in flight, then `SIGKILL` of the worker. A replacement worker started immediately. Reaper settings were the production defaults (`STALE_LOCK_SECONDS=60`, `REAPER_INTERVAL_SECONDS=30`).

| Check | Result |
|-------|--------|
| Saw `in_flight` before kill | yes |
| Succeeded after recovery | **40 / 40** |
| Dropped | **0** |
| Dead letter | 0 |

Raw outputs: [`benchmarks/k6_ingest_150rps.json`](benchmarks/k6_ingest_150rps.json), [`benchmarks/results.json`](benchmarks/results.json).

## Schema

Canonical DDL lives in [`sql/schema.sql`](sql/schema.sql). Alembic revision `001_initial` applies the same file. Partial indexes:

- `idx_deliveries_claimable` on `(next_attempt_at) WHERE status = 'pending'`
- `idx_deliveries_stale_locks` on `(locked_at) WHERE status = 'in_flight'`

## Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `DATABASE_URL` | local Postgres | Async SQLAlchemy URL |
| `REDIS_URL` | local Redis | Token-bucket store |
| `CORS_ORIGINS` | localhost dashboard origins | Comma-separated browser origins |
| `TETHER_ADMIN_TOKEN` | unset | When set, `POST /v1/tenants` requires `X-Admin-Token` |
| `WORKER_BATCH_SIZE` | 25 | Claim batch size |
| `REAPER_INTERVAL_SECONDS` | 30 | Reaper period |
| `STALE_LOCK_SECONDS` | 60 | In-flight lock timeout |

## Layout

```
app/            FastAPI ingestion and management API
worker/         Claim loop, signed delivery, backoff, reaper
receiver/       Mock webhook target for demos and k6
dashboard/      Vite + React + TypeScript operations UI
sql/schema.sql  Canonical PostgreSQL schema
alembic/        Migration bootstrap
benchmarks/     k6 ingest test, Python reliability suite, measured results
tests/          Unit and integration pytest suite
```
