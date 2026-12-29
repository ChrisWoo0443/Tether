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
    subgraph WorkerProcess[Worker process]
        Worker[Delivery loop]
        Reaper[Stale-lock reaper]
    end
    Worker -->|SKIP LOCKED claim + results| PG
    Reaper -->|reset stale in_flight| PG
    Worker -->|HMAC-signed POST| Dest[Tenant endpoint]
    Dest -.->|HTTP response| Worker
```

**Ingest path.** `POST /v1/events` authenticates `X-API-Key`, enforces a per-tenant Redis token bucket, and inserts the event with `ON CONFLICT (tenant_id, idempotency_key) DO NOTHING`. A new event returns `202` and fans out one `deliveries` row per active endpoint in the same transaction. A duplicate key returns `200` with the original `event_id`.

**Delivery path.** Workers claim up to 25 due rows (never more than they have free slots, 50 by default) with `FOR UPDATE SKIP LOCKED`, mark them `in_flight`, and POST a signed JSON envelope. Every attempt is written to `delivery_attempts`. Success marks `succeeded`. Failure increments `attempt_count` and either schedules `next_attempt_at = NOW() + min(5 * 2^attempt, 300) + jitter` or moves the row to `dead_letter`.

**Crash recovery.** A reaper runs every 30 seconds and returns `in_flight` rows whose `locked_at` is older than 90 seconds to `pending`. A worker only saves a result if it still holds the lock it claimed with. SIGTERM/SIGINT stops claiming and drains in-flight HTTP calls.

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

Manage endpoints:

```bash
curl -s http://localhost:8000/v1/endpoints -H "X-API-Key: $API_KEY"
# stop sending new events (retries already queued still run)
curl -s -X PATCH http://localhost:8000/v1/endpoints/$ENDPOINT_ID \
  -H "X-API-Key: $API_KEY" -H 'Content-Type: application/json' -d '{"is_active":false}'
# new signing secret, effective from the next send
curl -s -X POST http://localhost:8000/v1/endpoints/$ENDPOINT_ID/rotate-secret -H "X-API-Key: $API_KEY"
# only for endpoints with no deliveries (409 otherwise)
curl -s -X DELETE http://localhost:8000/v1/endpoints/$ENDPOINT_ID -H "X-API-Key: $API_KEY"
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
TARGET_RPS=600 DURATION=30s k6 run benchmarks/k6_load_test.js
```

The API must allow the receiver's private address: set `PRIVATE_ENDPOINT_HOSTS=localhost,127.0.0.1` for native processes, or pass `RECEIVER_URL=http://receiver:8081/webhook` against Compose.

The script creates a tenant and endpoint, then drives `POST /v1/events` at a constant arrival rate and prints events/sec plus p50/p95/p99 ingest latency.

The Python suite exercises ingest, end-to-end delivery, 10% receiver failures, idempotency, and worker crash recovery. It expects the API and mock receiver to already be running, and it spawns worker processes itself:

```bash
python benchmarks/run_benchmarks.py
# writes benchmarks/results.json
```

## Benchmarks

The Mac figures below were measured before the worker concurrency, lock ownership and endpoint address checks were added.

Measured on 2026-12-26 on a MacBook Pro with an **Apple M4 Pro** (14 cores, 24 GiB RAM) running macOS 27.0.1. FastAPI, 2 async workers, and the mock receiver ran as native host processes (Python 3.12.12, k6 v2.4.0). PostgreSQL 16.16 and Redis 7.4.12 ran in Docker Compose. Tables were truncated before each headline run.

### Sustained ingestion (`POST /v1/events`)

k6 constant-arrival, **600 target RPS**, 30s, API + Redis rate limit + Postgres transactional fan-out to 1 endpoint, no worker drain during the run:

| Metric | Value |
|--------|-------|
| Achieved throughput | **599.78 events/sec** |
| Fail rate | 0 |
| Requests | 18,003 |
| p50 API latency | **3.88 ms** |
| p95 API latency | **6.16 ms** |
| p99 API latency | **42.37 ms** |

Reproduce:

```bash
# truncate for a clean run, then:
TARGET_RPS=600 DURATION=30s PREALLOCATED_VUS=100 MAX_VUS=250 k6 run benchmarks/k6_load_test.js
```

The same ingest path at 150 RPS for 30s held **149.99 events/sec** with 0 failures and p50 / p95 / p99 of **7.45 / 13.11 / 15.97 ms**.

Capacity sweep on a clean database (20s unless noted). Every run below 900 RPS completed with 0 failures:

| Target RPS | Achieved | p50 | p95 | p99 |
|------------|----------|-----|-----|-----|
| 150 (30s) | 149.99 | 7.45 ms | 13.11 ms | 15.97 ms |
| 200 | 199.92 | 5.07 ms | 8.44 ms | 13.13 ms |
| 300 | 299.89 | 3.47 ms | 4.65 ms | 6.18 ms |
| 400 | 399.82 | 3.56 ms | 4.56 ms | 9.12 ms |
| 500 | 499.75 | 3.55 ms | 5.31 ms | 21.21 ms |
| 600 (30s) | **599.78** | **3.88 ms** | **6.16 ms** | **42.37 ms** |
| 700 | 699.45 | 4.12 ms | 21.59 ms | 62.54 ms |
| 800 | 799.36 | 5.09 ms | 92.92 ms | 322.33 ms |
| 900 | 763.37 | 58.10 ms | 1966.99 ms | 3104.07 ms |

600 events/sec is the sustained rate reported here: the API held the arrival rate with p95 under 10 ms. 800 RPS still completed with 0 failures, but tail latency rose. At 900 RPS the generator could not keep the arrival rate and p95 exceeded 1s.

Closed-loop Python ingest with 32 concurrent clients, 2 workers draining the queue, 20s (`benchmarks/run_benchmarks.py`):

| Metric | Value |
|--------|-------|
| Accepted events | 13375 / 0 failed |
| Throughput | **667.28 events/sec** |
| p50 / p95 / p99 | 46.69 / 59.95 / 75.91 ms |

Closed-loop latency is higher because 32 clients keep the API busy; use the k6 open-loop numbers for per-request latency at a fixed arrival rate.

### End-to-end delivery

200 events, 1 endpoint, 2 workers, mock receiver with 0 injected latency:

| Metric | Value |
|--------|-------|
| Succeeded | **200 / 200** (0 dead-letter) |
| Wall time | 2.157 s |
| Delivery throughput | **92.71 deliveries/sec** |
| Attempt latency p50 / p95 / p99 | **30.5 / 87.1 / 112.0 ms** |

Same batch with the receiver injecting **10% transient HTTP 500s**:

| Metric | Value |
|--------|-------|
| Succeeded | **200 / 200** (0 dead-letter) |
| Attempts | 222 (22 retries) |
| Wall time | 32.954 s |
| Delivery throughput | 6.07 deliveries/sec |
| Attempt latency p50 / p95 / p99 | 25.0 / 74.9 / 123.0 ms |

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

Raw outputs: [`benchmarks/k6_ingest_600rps.json`](benchmarks/k6_ingest_600rps.json), [`benchmarks/k6_ingest_150rps.json`](benchmarks/k6_ingest_150rps.json), [`benchmarks/results.json`](benchmarks/results.json).

### Windows PC (AMD Ryzen 7 9850X3D)

Measured on 2026-12-27 on an **AMD Ryzen 7 9850X3D** (8 cores, 16 threads, 32 GB RAM) running Windows 11 Home (build 26300). Everything, including k6 v2.4.0 and the benchmark script, ran in Linux containers on Docker 29.7.2 (16 CPUs, about 15 GiB available): Python 3.12.16, PostgreSQL 16.16, Redis 7.4.12. Each figure is from a single run, and other containers were using some CPU.

This setup differs from the Mac one (app processes in containers rather than native), so the two are not a like-for-like hardware comparison.

#### Sustained ingestion, k6 constant-arrival, 30s, no worker drain

| Target RPS | Achieved | p50 | p95 | p99 | Failures |
|------------|----------|-----|-----|-----|----------|
| 150 | 149.92 | 5.65 ms | 6.76 ms | 8.88 ms | 0 |
| 300 | 299.88 | 6.79 ms | 9.64 ms | 21.94 ms | 0 |
| 600 | 365.39 | 74.26 ms | 2548.07 ms | 3838.20 ms | 0 |

The 600 RPS target was not reached on this setup.

Closed-loop ingest (32 clients, 2 workers draining, 20s): 6,291 accepted, 0 failed, **313.19 events/sec**, p50 / p95 / p99 of 100.83 / 117.32 / 127.63 ms.

#### End-to-end delivery, 200 events, 2 workers

| Metric | 0% failures | 10% HTTP 500s |
|--------|-------------|---------------|
| Succeeded | 200 / 200 | 200 / 200 |
| Attempts | 200 | 226 |
| Wall time | 1.265 s | 33.252 s |
| Deliveries/sec | 158.09 | 6.01 |
| Attempt latency p50 / p95 / p99 | 20.5 / 64.5 / 100.1 ms | 18.0 / 50.0 / 63.8 ms |

#### Reliability

| Check | Result |
|-------|--------|
| 64 concurrent requests with one `Idempotency-Key` | 1 event, 1 delivery |
| Worker `SIGKILL`ed mid-flight (`STALE_LOCK_SECONDS=90`) | 40 / 40 succeeded, 0 dropped |

Raw suite output: [`benchmarks/results_windows.json`](benchmarks/results_windows.json).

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
| `PRIVATE_ENDPOINT_HOSTS` | unset | Comma-separated hostnames allowed to resolve to private addresses. All other endpoints must be public |
| `TETHER_ADMIN_TOKEN` | unset | When set, `POST /v1/tenants` requires `X-Admin-Token` |
| `WORKER_BATCH_SIZE` | 25 | Claim batch size |
| `WORKER_CONCURRENCY` | 50 | Max deliveries in progress per worker |
| `REAPER_INTERVAL_SECONDS` | 30 | Reaper period |
| `STALE_LOCK_SECONDS` | 90 | In-flight lock timeout |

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
