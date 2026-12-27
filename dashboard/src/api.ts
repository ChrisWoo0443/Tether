import type {
  Attempt,
  DeliveryList,
  EndpointOut,
  EventAccepted,
  MetricsSummary,
  ReplayOut,
  StatusFilter,
  TenantCreated,
  Timeline,
} from "./types";

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init: RequestInit = {}, apiKey?: string): Promise<T> {
  const headers = new Headers(init.headers);
  if (apiKey) {
    headers.set("X-API-Key", apiKey);
  }
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`${API_BASE}${path}`, { ...init, headers });
  if (!response.ok) {
    const detail = await response.text();
    throw new ApiError(response.status, detail || response.statusText);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export function createTenant(name: string, rateLimitRps = 1000): Promise<TenantCreated> {
  return request<TenantCreated>("/v1/tenants", {
    method: "POST",
    body: JSON.stringify({ name, rate_limit_rps: rateLimitRps }),
  });
}

export function createEndpoint(
  apiKey: string,
  url: string,
  signingSecret = "dashboard-demo-secret",
): Promise<EndpointOut> {
  return request<EndpointOut>(
    "/v1/endpoints",
    {
      method: "POST",
      body: JSON.stringify({
        url,
        signing_secret: signingSecret,
        max_attempts: 5,
        timeout_ms: 5000,
      }),
    },
    apiKey,
  );
}

export function fetchMetrics(apiKey: string): Promise<MetricsSummary> {
  return request<MetricsSummary>("/v1/metrics", {}, apiKey);
}

export function fetchDeliveries(
  apiKey: string,
  options: { status: StatusFilter; cursor?: string | null; limit?: number },
): Promise<DeliveryList> {
  const params = new URLSearchParams();
  params.set("limit", String(options.limit ?? 20));
  if (options.status !== "all") {
    params.set("status", options.status);
  }
  if (options.cursor) {
    params.set("cursor", options.cursor);
  }
  return request<DeliveryList>(`/v1/deliveries?${params.toString()}`, {}, apiKey);
}

export function fetchAttempts(apiKey: string, deliveryId: string): Promise<Attempt[]> {
  return request<Attempt[]>(`/v1/deliveries/${deliveryId}/attempts`, {}, apiKey);
}

export function fetchTimeline(apiKey: string, deliveryId: string): Promise<Timeline> {
  return request<Timeline>(`/v1/deliveries/${deliveryId}/timeline`, {}, apiKey);
}

export function replayDelivery(apiKey: string, deliveryId: string): Promise<ReplayOut> {
  return request<ReplayOut>(`/v1/deliveries/${deliveryId}/replay`, { method: "POST" }, apiKey);
}

export function sendEvent(
  apiKey: string,
  eventType: string,
  payload: Record<string, unknown>,
  idempotencyKey: string,
): Promise<EventAccepted> {
  return request<EventAccepted>(
    "/v1/events",
    {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify({ event_type: eventType, payload }),
    },
    apiKey,
  );
}

export function fetchHealth(): Promise<{ status: string; postgres: boolean; redis: boolean }> {
  return request("/healthz");
}
