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

Raw suite output: [`results_windows.json`](results_windows.json).
