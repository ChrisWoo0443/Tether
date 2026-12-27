export type DeliveryStatus = "pending" | "in_flight" | "succeeded" | "dead_letter";

export type StatusFilter = "all" | DeliveryStatus;

export interface TenantCreated {
  id: string;
  name: string;
  api_key: string;
  rate_limit_rps: number;
  created_at: string;
}

export interface EndpointOut {
  id: string;
  tenant_id: string;
  url: string;
  signing_secret: string;
  is_active: boolean;
  max_attempts: number;
  timeout_ms: number;
  created_at: string;
}

export interface EventAccepted {
  event_id: string;
  idempotency_key: string;
  duplicate: boolean;
  delivery_ids: string[];
}

export interface Delivery {
  id: string;
  event_id: string;
  endpoint_id: string;
  tenant_id: string;
  status: DeliveryStatus;
  attempt_count: number;
  max_attempts: number;
  next_attempt_at: string;
  locked_at: string | null;
  locked_by: string | null;
  last_http_status: number | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface DeliveryList {
  items: Delivery[];
  next_cursor: string | null;
}

export interface Attempt {
  id: number;
  delivery_id: string;
  attempt_number: number;
  http_status: number | null;
  latency_ms: number | null;
  response_snippet: string | null;
  error: string | null;
  created_at: string;
}

export interface MetricsSummary {
  queue_depth: number;
  in_flight: number;
  dead_letter: number;
  succeeded: number;
  success_rate: number | null;
  latency_ms: {
    p50: number | null;
    p95: number | null;
    p99: number | null;
  };
}

export interface ReplayOut {
  id: string;
  status: DeliveryStatus;
  attempt_count: number;
  next_attempt_at: string;
}

export interface TimelineStep {
  index: number;
  kind: string;
  occurred_at: string;
  inferred: boolean;
  location: "api" | "postgres" | "worker" | "destination" | string;
  blocker: string;
  action: string;
  detail: Record<string, unknown>;
}

export interface Timeline {
  delivery_id: string;
  source: "recorded" | "reconstructed";
  steps: TimelineStep[];
}
