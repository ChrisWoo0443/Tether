#!/usr/bin/env python3
"""Reproducible Tether benchmarks against a live local stack.

Prerequisites:
  - PostgreSQL and Redis reachable by the API
  - FastAPI API on BASE_URL (default http://127.0.0.1:8000)
  - Mock receiver on RECEIVER_URL (default http://127.0.0.1:8081)

The script can spawn worker processes itself (default) so crash-recovery
can SIGKILL a worker mid-flight.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import signal
import statistics
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class LatencyStats:
    count: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    mean_ms: float
    min_ms: float
    max_ms: float


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (pct / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    weight = rank - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


def summarize(latencies_ms: list[float]) -> LatencyStats:
    if not latencies_ms:
        return LatencyStats(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    return LatencyStats(
        count=len(latencies_ms),
        p50_ms=round(percentile(latencies_ms, 50), 3),
        p95_ms=round(percentile(latencies_ms, 95), 3),
        p99_ms=round(percentile(latencies_ms, 99), 3),
        mean_ms=round(statistics.fmean(latencies_ms), 3),
        min_ms=round(min(latencies_ms), 3),
        max_ms=round(max(latencies_ms), 3),
    )


class WorkerPool:
    def __init__(self, count: int, extra_env: dict[str, str] | None = None) -> None:
        self.count = count
        self.extra_env = extra_env or {}
        self.procs: list[subprocess.Popen[bytes]] = []

    def start(self) -> None:
        env = os.environ.copy()
        env.update(self.extra_env)
        env.setdefault("PYTHONUNBUFFERED", "1")
        for _ in range(self.count):
            proc = subprocess.Popen(
                [sys.executable, "-m", "worker.main"],
                cwd=ROOT,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.procs.append(proc)

    def kill_one(self) -> int:
        if not self.procs:
            raise RuntimeError("no worker process to kill")
        proc = self.procs.pop(0)
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)
        return proc.pid

    def stop(self) -> None:
        for proc in self.procs:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
        deadline = time.time() + 10
        for proc in self.procs:
            remaining = max(0.1, deadline - time.time())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        self.procs.clear()


async def wait_for(url: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    async with httpx.AsyncClient() as client:
        while time.time() < deadline:
            try:
                response = await client.get(url, timeout=1.0)
                if response.status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.2)
    raise RuntimeError(f"timed out waiting for {url}")


async def bootstrap(client: httpx.AsyncClient, receiver_webhook: str) -> str:
    tenant = await client.post(
        "/v1/tenants",
        json={"name": f"bench-{uuid.uuid4().hex[:8]}", "rate_limit_rps": 10000},
    )
    tenant.raise_for_status()
    api_key = tenant.json()["api_key"]
    endpoint = await client.post(
        "/v1/endpoints",
        headers={"X-API-Key": api_key},
        json={
            "url": receiver_webhook,
            "signing_secret": "bench-signing-secret",
            "max_attempts": 5,
            "timeout_ms": 5000,
        },
    )
    endpoint.raise_for_status()
    return api_key


async def set_receiver(receiver_base: str, failure_rate: float, latency_ms: int = 0) -> None:
    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"{receiver_base}/config",
            json={"failure_rate": failure_rate, "latency_ms": latency_ms, "fail_status": 500},
        )
        response.raise_for_status()
        reset = await client.post(f"{receiver_base}/reset")
        reset.raise_for_status()


async def ingest_load(
    client: httpx.AsyncClient,
    api_key: str,
    *,
    duration_s: float,
    concurrency: int,
) -> dict[str, Any]:
    latencies: list[float] = []
    accepted = 0
    failed = 0
    stop_at = time.perf_counter() + duration_s
    lock = asyncio.Lock()

    async def worker(worker_id: int) -> None:
        nonlocal accepted, failed
        seq = 0
        while time.perf_counter() < stop_at:
            seq += 1
            key = f"ingest-{worker_id}-{seq}-{uuid.uuid4().hex}"
            started = time.perf_counter()
            try:
                response = await client.post(
                    "/v1/events",
                    headers={"X-API-Key": api_key, "Idempotency-Key": key},
                    json={"event_type": "bench.ingest", "payload": {"seq": seq}},
                )
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                async with lock:
                    latencies.append(elapsed_ms)
                    if response.status_code == 202:
                        accepted += 1
                    else:
                        failed += 1
            except httpx.HTTPError:
                async with lock:
                    failed += 1

    started = time.perf_counter()
    await asyncio.gather(*[worker(i) for i in range(concurrency)])
    elapsed = time.perf_counter() - started
    stats = summarize(latencies)
    return {
        "duration_s": round(elapsed, 3),
        "concurrency": concurrency,
        "accepted": accepted,
        "failed": failed,
        "events_per_sec": round(accepted / elapsed, 2) if elapsed else 0.0,
        "latency": asdict(stats),
    }


async def list_all_deliveries(client: httpx.AsyncClient, api_key: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 200}
        if cursor:
            params["cursor"] = cursor
        response = await client.get(
            "/v1/deliveries",
            headers={"X-API-Key": api_key},
            params=params,
        )
        response.raise_for_status()
        body = response.json()
        items.extend(body["items"])
        cursor = body["next_cursor"]
        if not cursor:
            return items


async def collect_attempt_latencies(
    client: httpx.AsyncClient,
    api_key: str,
    deliveries: list[dict[str, Any]],
) -> list[float]:
    latencies: list[float] = []
    for delivery in deliveries:
        response = await client.get(
            f"/v1/deliveries/{delivery['id']}/attempts",
            headers={"X-API-Key": api_key},
        )
        response.raise_for_status()
        for attempt in response.json():
            if attempt["latency_ms"] is not None:
                latencies.append(float(attempt["latency_ms"]))
    return latencies


async def wait_for_terminal(
    client: httpx.AsyncClient,
    api_key: str,
    expected: int,
    timeout_s: float,
) -> list[dict[str, Any]]:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        deliveries = await list_all_deliveries(client, api_key)
        terminal = [d for d in deliveries if d["status"] in {"succeeded", "dead_letter"}]
        if len(deliveries) >= expected and len(terminal) >= expected:
            return deliveries
        await asyncio.sleep(0.25)
    deliveries = await list_all_deliveries(client, api_key)
    raise TimeoutError(
        f"only {sum(1 for d in deliveries if d['status'] in {'succeeded', 'dead_letter'})}"
        f"/{expected} deliveries reached a terminal state"
    )


async def publish_batch(
    client: httpx.AsyncClient,
    api_key: str,
    count: int,
    prefix: str,
) -> list[str]:
    delivery_ids: list[str] = []

    async def one(index: int) -> None:
        response = await client.post(
            "/v1/events",
            headers={"X-API-Key": api_key, "Idempotency-Key": f"{prefix}-{index}"},
            json={"event_type": "bench.e2e", "payload": {"i": index}},
        )
        response.raise_for_status()
        delivery_ids.extend(response.json()["delivery_ids"])

    await asyncio.gather(*[one(i) for i in range(count)])
    return delivery_ids


async def run_e2e(
    client: httpx.AsyncClient,
    api_key: str,
    receiver_base: str,
    *,
    count: int,
    failure_rate: float,
    timeout_s: float,
) -> dict[str, Any]:
    await set_receiver(receiver_base, failure_rate=failure_rate)
    started = time.perf_counter()
    await publish_batch(client, api_key, count, prefix=f"e2e-{failure_rate}-{uuid.uuid4().hex[:6]}")
    deliveries = await wait_for_terminal(client, api_key, expected=count, timeout_s=timeout_s)
    elapsed = time.perf_counter() - started
    succeeded = sum(1 for d in deliveries if d["status"] == "succeeded")
    dead = sum(1 for d in deliveries if d["status"] == "dead_letter")
    latencies = await collect_attempt_latencies(client, api_key, deliveries)
    return {
        "events": count,
        "failure_rate": failure_rate,
        "elapsed_s": round(elapsed, 3),
        "deliveries_per_sec": round(succeeded / elapsed, 2) if elapsed else 0.0,
        "succeeded": succeeded,
        "dead_letter": dead,
        "attempt_latency": asdict(summarize(latencies)),
        "attempts": len(latencies),
    }


async def run_idempotency(
    client: httpx.AsyncClient,
    api_key: str,
    concurrency: int,
) -> dict[str, Any]:
    key = f"idem-{uuid.uuid4().hex}"
    payload = {"event_type": "bench.idempotent", "payload": {"k": key}}
    headers = {"X-API-Key": api_key, "Idempotency-Key": key}

    async def one() -> httpx.Response:
        return await client.post("/v1/events", headers=headers, json=payload)

    responses = await asyncio.gather(*[one() for _ in range(concurrency)])
    statuses = [response.status_code for response in responses]
    event_ids = {response.json()["event_id"] for response in responses}
    delivery_ids = {tuple(response.json()["delivery_ids"]) for response in responses}
    deliveries = await list_all_deliveries(client, api_key)
    matching = [d for d in deliveries if d["event_id"] in event_ids]
    return {
        "concurrency": concurrency,
        "status_202": statuses.count(202),
        "status_200": statuses.count(200),
        "other_statuses": sorted({s for s in statuses if s not in {200, 202}}),
        "unique_event_ids": len(event_ids),
        "unique_delivery_id_sets": len(delivery_ids),
        "deliveries_for_event": len(matching),
        "passed": (
            statuses.count(202) == 1
            and statuses.count(200) == concurrency - 1
            and len(event_ids) == 1
            and len(matching) == 1
        ),
    }


async def run_chaos(
    base_url: str,
    receiver_base: str,
    receiver_webhook: str,
    *,
    events: int,
    stale_lock_seconds: int,
    reaper_interval_seconds: float,
) -> dict[str, Any]:
    await set_receiver(receiver_base, failure_rate=0.0, latency_ms=150)
    pool = WorkerPool(
        1,
        extra_env={
            "STALE_LOCK_SECONDS": str(stale_lock_seconds),
            "REAPER_INTERVAL_SECONDS": str(reaper_interval_seconds),
        },
    )
    pool.start()
    killed_pid = None
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
            api_key = await bootstrap(client, receiver_webhook)
            await publish_batch(client, api_key, events, prefix=f"chaos-{uuid.uuid4().hex[:6]}")

            saw_in_flight = False
            deadline = time.time() + 10
            while time.time() < deadline:
                deliveries = await list_all_deliveries(client, api_key)
                if any(d["status"] == "in_flight" for d in deliveries):
                    saw_in_flight = True
                    break
                if deliveries and all(d["status"] == "succeeded" for d in deliveries):
                    break
                await asyncio.sleep(0.05)

            killed_pid = pool.kill_one()
            replacement = WorkerPool(
                1,
                extra_env={
                    "STALE_LOCK_SECONDS": str(stale_lock_seconds),
                    "REAPER_INTERVAL_SECONDS": str(reaper_interval_seconds),
                },
            )
            replacement.start()
            try:
                timeout_s = stale_lock_seconds + reaper_interval_seconds + 30
                deliveries = await wait_for_terminal(
                    client, api_key, expected=events, timeout_s=timeout_s
                )
            finally:
                replacement.stop()

            succeeded = sum(1 for d in deliveries if d["status"] == "succeeded")
            dropped = events - succeeded
            return {
                "events": events,
                "saw_in_flight_before_kill": saw_in_flight,
                "killed_pid": killed_pid,
                "stale_lock_seconds": stale_lock_seconds,
                "reaper_interval_seconds": reaper_interval_seconds,
                "succeeded": succeeded,
                "dead_letter": sum(1 for d in deliveries if d["status"] == "dead_letter"),
                "dropped": dropped,
                "passed": succeeded == events and dropped == 0,
            }
    finally:
        pool.stop()
        await set_receiver(receiver_base, failure_rate=0.0, latency_ms=0)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.getenv("BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument(
        "--receiver-url", default=os.getenv("RECEIVER_URL", "http://127.0.0.1:8081")
    )
    parser.add_argument(
        "--receiver-webhook",
        default=os.getenv("RECEIVER_WEBHOOK", "http://127.0.0.1:8081/webhook"),
    )
    parser.add_argument("--ingest-duration", type=float, default=20.0)
    parser.add_argument("--ingest-concurrency", type=int, default=32)
    parser.add_argument("--e2e-events", type=int, default=200)
    parser.add_argument("--idempotency-concurrency", type=int, default=64)
    parser.add_argument("--chaos-events", type=int, default=40)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--spawn-workers", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--chaos-stale-lock-seconds", type=int, default=60)
    parser.add_argument("--chaos-reaper-interval-seconds", type=float, default=30.0)
    parser.add_argument(
        "--output",
        default=str(ROOT / "benchmarks" / "results.json"),
    )
    args = parser.parse_args()

    await wait_for(f"{args.base_url}/healthz")
    await wait_for(f"{args.receiver_url}/healthz")

    results: dict[str, Any] = {
        "base_url": args.base_url,
        "receiver_url": args.receiver_url,
        "spawn_workers": args.spawn_workers,
        "workers": args.workers if args.spawn_workers else "external",
    }

    pool = WorkerPool(args.workers) if args.spawn_workers else None
    if pool:
        pool.start()
        await asyncio.sleep(0.5)

    try:
        async with httpx.AsyncClient(base_url=args.base_url, timeout=15.0) as client:
            api_key = await bootstrap(client, args.receiver_webhook)
            await set_receiver(args.receiver_url, failure_rate=0.0)
            results["ingest"] = await ingest_load(
                client,
                api_key,
                duration_s=args.ingest_duration,
                concurrency=args.ingest_concurrency,
            )

            e2e_key = await bootstrap(client, args.receiver_webhook)
            results["e2e_success"] = await run_e2e(
                client,
                e2e_key,
                args.receiver_url,
                count=args.e2e_events,
                failure_rate=0.0,
                timeout_s=60.0,
            )

            retry_key = await bootstrap(client, args.receiver_webhook)
            results["e2e_retry_10pct"] = await run_e2e(
                client,
                retry_key,
                args.receiver_url,
                count=args.e2e_events,
                failure_rate=0.1,
                timeout_s=180.0,
            )

            idem_key = await bootstrap(client, args.receiver_webhook)
            results["idempotency"] = await run_idempotency(
                client,
                idem_key,
                concurrency=args.idempotency_concurrency,
            )
    finally:
        if pool:
            pool.stop()
        await set_receiver(args.receiver_url, failure_rate=0.0)

    results["chaos"] = await run_chaos(
        args.base_url,
        args.receiver_url,
        args.receiver_webhook,
        events=args.chaos_events,
        stale_lock_seconds=args.chaos_stale_lock_seconds,
        reaper_interval_seconds=args.chaos_reaper_interval_seconds,
    )

    output = Path(args.output)
    output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2))
    ok = results["idempotency"]["passed"] and results["chaos"]["passed"]
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
