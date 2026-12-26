import asyncio
import os
import random
from collections import deque
from typing import Any

from fastapi import FastAPI, Request, Response
from pydantic import BaseModel, Field

app = FastAPI(title="Tether mock receiver", version="0.1.0")

_received: deque[dict[str, Any]] = deque(maxlen=1000)
_lock = asyncio.Lock()


class ReceiverConfig(BaseModel):
    failure_rate: float = Field(ge=0.0, le=1.0)
    latency_ms: int = Field(ge=0, le=60_000)
    fail_status: int = Field(default=500, ge=400, le=599)


class RuntimeState:
    def __init__(self) -> None:
        self.failure_rate = float(os.getenv("FAILURE_RATE", "0"))
        self.latency_ms = int(os.getenv("LATENCY_MS", "0"))
        self.fail_status = int(os.getenv("FAIL_STATUS", "500"))
        self.signing_secret = os.getenv("SIGNING_SECRET")


state = RuntimeState()


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/config")
async def get_config() -> dict[str, Any]:
    return {
        "failure_rate": state.failure_rate,
        "latency_ms": state.latency_ms,
        "fail_status": state.fail_status,
        "received": len(_received),
    }


@app.post("/config")
async def set_config(body: ReceiverConfig) -> dict[str, Any]:
    state.failure_rate = body.failure_rate
    state.latency_ms = body.latency_ms
    state.fail_status = body.fail_status
    return await get_config()


@app.post("/reset")
async def reset() -> dict[str, int]:
    async with _lock:
        _received.clear()
    return {"received": 0}


@app.get("/received")
async def list_received() -> dict[str, Any]:
    async with _lock:
        items = list(_received)
    return {"count": len(items), "items": items}


@app.post("/webhook")
async def webhook(request: Request) -> Response:
    body = await request.body()
    if state.latency_ms:
        await asyncio.sleep(state.latency_ms / 1000.0)

    record = {
        "headers": {
            "x-webhook-id": request.headers.get("x-webhook-id"),
            "x-webhook-signature": request.headers.get("x-webhook-signature"),
            "x-webhook-event-type": request.headers.get("x-webhook-event-type"),
        },
        "body": body.decode("utf-8", errors="replace"),
    }
    async with _lock:
        _received.append(record)

    if state.failure_rate > 0 and random.random() < state.failure_rate:
        return Response(status_code=state.fail_status, content="injected failure")
    return Response(status_code=200, content="ok")
