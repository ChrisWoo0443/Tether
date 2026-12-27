from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator


class TenantCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    rate_limit_rps: int = Field(default=50, ge=1, le=10_000)


class TenantCreated(BaseModel):
    id: UUID
    name: str
    api_key: str
    rate_limit_rps: int
    created_at: datetime


class EndpointCreate(BaseModel):
    url: HttpUrl
    signing_secret: str | None = Field(default=None, min_length=8, max_length=256)
    is_active: bool = True
    max_attempts: int = Field(default=5, ge=1, le=25)
    timeout_ms: int = Field(default=5000, ge=100, le=60_000)

    @field_validator("url")
    @classmethod
    def require_http(cls, value: HttpUrl) -> HttpUrl:
        if value.scheme not in {"http", "https"}:
            raise ValueError("url must use http or https")
        return value


class EndpointUpdate(BaseModel):
    url: HttpUrl | None = None
    is_active: bool | None = None
    max_attempts: int | None = Field(default=None, ge=1, le=25)
    timeout_ms: int | None = Field(default=None, ge=100, le=60_000)

    @field_validator("url", "is_active", "max_attempts", "timeout_ms")
    @classmethod
    def reject_null(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("may be omitted, but not null")
        return value


class EndpointSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    url: str
    is_active: bool
    max_attempts: int
    timeout_ms: int
    created_at: datetime


class EndpointOut(EndpointSummary):
    signing_secret: str


class EventCreate(BaseModel):
    event_type: str = Field(min_length=1, max_length=200)
    payload: dict[str, Any] = Field(default_factory=dict)


class EventAccepted(BaseModel):
    event_id: UUID
    idempotency_key: str
    duplicate: bool
    delivery_ids: list[UUID]


DeliveryStatus = Literal["pending", "in_flight", "succeeded", "dead_letter"]


class DeliveryOut(BaseModel):
    id: UUID
    event_id: UUID
    endpoint_id: UUID
    tenant_id: UUID
    status: DeliveryStatus
    attempt_count: int
    max_attempts: int
    next_attempt_at: datetime
    locked_at: datetime | None
    locked_by: str | None
    last_http_status: int | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class DeliveryList(BaseModel):
    items: list[DeliveryOut]
    next_cursor: str | None


class AttemptOut(BaseModel):
    id: int
    delivery_id: UUID
    attempt_number: int
    http_status: int | None
    latency_ms: int | None
    response_snippet: str | None
    error: str | None
    created_at: datetime


class ReplayOut(BaseModel):
    id: UUID
    status: DeliveryStatus
    attempt_count: int
    next_attempt_at: datetime


class TimelineStepOut(BaseModel):
    index: int
    kind: str
    occurred_at: datetime
    inferred: bool
    location: str
    blocker: str
    action: str
    detail: dict[str, Any]


class TimelineOut(BaseModel):
    delivery_id: UUID
    source: Literal["recorded", "reconstructed"]
    steps: list[TimelineStepOut]


class LatencySummary(BaseModel):
    p50: float | None
    p95: float | None
    p99: float | None


class MetricsSummary(BaseModel):
    queue_depth: int
    in_flight: int
    dead_letter: int
    succeeded: int
    success_rate: float | None
    latency_ms: LatencySummary


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"]
    postgres: bool
    redis: bool
