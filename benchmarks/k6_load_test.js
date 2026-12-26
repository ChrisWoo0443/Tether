import http from "k6/http";
import { check, sleep } from "k6";
import { Rate, Trend } from "k6/metrics";

const ingestFail = new Rate("tether_ingest_failed");
const ingestLatency = new Trend("tether_ingest_duration", true);

export const options = {
  scenarios: {
    ingest: {
      executor: "constant-arrival-rate",
      rate: Number(__ENV.TARGET_RPS || 50),
      timeUnit: "1s",
      duration: __ENV.DURATION || "30s",
      preAllocatedVUs: Number(__ENV.PREALLOCATED_VUS || 20),
      maxVUs: Number(__ENV.MAX_VUS || 100),
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.05"],
    tether_ingest_failed: ["rate<0.05"],
    tether_ingest_duration: ["p(95)<250", "p(99)<500"],
  },
};

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const RECEIVER_URL = __ENV.RECEIVER_URL || "http://localhost:8081/webhook";

export function setup() {
  const tenantRes = http.post(
    `${BASE_URL}/v1/tenants`,
    JSON.stringify({ name: `k6-${Date.now()}`, rate_limit_rps: 10000 }),
    { headers: { "Content-Type": "application/json" } },
  );
  check(tenantRes, { "tenant created": (r) => r.status === 201 });
  const apiKey = tenantRes.json("api_key");

  const endpointRes = http.post(
    `${BASE_URL}/v1/endpoints`,
    JSON.stringify({
      url: RECEIVER_URL,
      signing_secret: "k6-signing-secret",
      max_attempts: 5,
      timeout_ms: 5000,
    }),
    {
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": apiKey,
      },
    },
  );
  check(endpointRes, { "endpoint created": (r) => r.status === 201 });

  return { apiKey };
}

export default function (data) {
  const idempotencyKey = `${__VU}-${__ITER}-${Date.now()}`;
  const res = http.post(
    `${BASE_URL}/v1/events`,
    JSON.stringify({
      event_type: "load.test",
      payload: { vu: __VU, iter: __ITER },
    }),
    {
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": data.apiKey,
        "Idempotency-Key": idempotencyKey,
      },
    },
  );

  ingestLatency.add(res.timings.duration);
  const ok = res.status === 202 || res.status === 200;
  ingestFail.add(!ok);
  check(res, {
    "event accepted": () => ok,
  });
  sleep(0);
}

export function handleSummary(data) {
  const duration = data.metrics.tether_ingest_duration;
  const failed = data.metrics.tether_ingest_failed;
  const reqs = data.metrics.http_reqs;
  const summary = {
    events_per_sec: reqs ? reqs.values.rate : null,
    p50_ms: duration ? duration.values["p(50)"] : duration ? duration.values.med : null,
    p95_ms: duration ? duration.values["p(95)"] : null,
    p99_ms: duration ? duration.values["p(99)"] : null,
    fail_rate: failed ? failed.values.rate : null,
  };
  return {
    stdout: `${JSON.stringify(summary, null, 2)}\n`,
  };
}
