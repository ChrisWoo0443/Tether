import { useCallback, useEffect, useRef, useState } from "react";
import {
  createEndpoint,
  createTenant,
  fetchAttempts,
  fetchDeliveries,
  fetchHealth,
  fetchMetrics,
  fetchTimeline,
  replayDelivery,
  sendEvent,
} from "./api";
import type { Attempt, Delivery, MetricsSummary, StatusFilter, Timeline } from "./types";

const STORAGE_KEY = "tether.dashboard.apiKey";
const DEFAULT_RECEIVER =
  import.meta.env.VITE_RECEIVER_WEBHOOK_URL ?? "http://127.0.0.1:8081/webhook";

const STATUS_FILTERS: { value: StatusFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "pending", label: "Pending" },
  { value: "in_flight", label: "In flight" },
  { value: "succeeded", label: "Succeeded" },
  { value: "dead_letter", label: "Dead letter" },
];

function formatMs(value: number | null | undefined): string {
  if (value === null || value === undefined) {
    return "—";
  }
  return `${value.toFixed(value >= 10 ? 0 : 1)} ms`;
}

function formatRate(value: number | null): string {
  if (value === null) {
    return "—";
  }
  return `${(value * 100).toFixed(1)}%`;
}

function formatTime(value: string): string {
  return new Date(value).toISOString().replace("T", " ").replace(/\.\d+Z$/, "Z");
}

function statusLabel(status: string): string {
  return status.replace("_", " ");
}

const STAGES = ["api", "postgres", "worker", "destination"] as const;

function locationLabel(location: string): string {
  if (location === "api") return "API";
  if (location === "postgres") return "Postgres";
  if (location === "worker") return "Worker";
  if (location === "destination") return "Destination";
  return location;
}

function blockerLabel(blocker: string): string {
  if (blocker === "none") return "Nothing";
  if (blocker === "queue") return "Waiting in queue";
  if (blocker === "worker_lock") return "Worker holds the lock";
  if (blocker === "destination") return "Waiting on the endpoint";
  if (blocker === "backoff") return "Waiting for retry";
  if (blocker === "dead_letter") return "Parked in dead letter";
  return blocker;
}

function isFinished(status: string): boolean {
  return status === "succeeded" || status === "dead_letter";
}

export default function App() {
  const [apiKey, setApiKey] = useState(() => localStorage.getItem(STORAGE_KEY) ?? "");
  const [apiKeyDraft, setApiKeyDraft] = useState(apiKey);
  const [health, setHealth] = useState("checking");
  const [metrics, setMetrics] = useState<MetricsSummary | null>(null);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [deliveries, setDeliveries] = useState<Delivery[]>([]);
  const [cursorStack, setCursorStack] = useState<(string | null)[]>([null]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [selected, setSelected] = useState<Delivery | null>(null);
  const [attempts, setAttempts] = useState<Attempt[]>([]);
  const [stepperOpen, setStepperOpen] = useState(false);
  const [timeline, setTimeline] = useState<Timeline | null>(null);
  const [stepIndex, setStepIndex] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sendOpen, setSendOpen] = useState(false);

  const [receiverUrl, setReceiverUrl] = useState(DEFAULT_RECEIVER);
  const [eventType, setEventType] = useState("order.created");
  const [payloadText, setPayloadText] = useState('{"order_id":"1001","total":42}');
  const [idempotencyKey, setIdempotencyKey] = useState("demo-order-1001");

  const currentCursor = cursorStack[cursorStack.length - 1] ?? null;
  const requestGen = useRef(0);
  const selectedRef = useRef<Delivery | null>(null);
  selectedRef.current = selected;

  const persistKey = (value: string) => {
    requestGen.current += 1;
    setApiKey(value);
    setApiKeyDraft(value);
    setSelected(null);
    selectedRef.current = null;
    setAttempts([]);
    setStepperOpen(false);
    setTimeline(null);
    setStepIndex(0);
    setCursorStack([null]);
    setError(null);
    setNotice(null);
    if (value) {
      localStorage.setItem(STORAGE_KEY, value);
    } else {
      localStorage.removeItem(STORAGE_KEY);
    }
  };

  const refreshHealth = useCallback(async () => {
    try {
      const result = await fetchHealth();
      setHealth(result.status === "ok" ? "ok" : "degraded");
    } catch {
      setHealth("down");
    }
  }, []);

  const refreshData = useCallback(async () => {
    if (!apiKey) {
      setMetrics(null);
      setDeliveries([]);
      return;
    }
    const gen = requestGen.current;
    try {
      const [nextMetrics, page] = await Promise.all([
        fetchMetrics(apiKey),
        fetchDeliveries(apiKey, { status: statusFilter, cursor: currentCursor, limit: 25 }),
      ]);
      if (gen !== requestGen.current) {
        return;
      }
      setMetrics(nextMetrics);
      setDeliveries(page.items);
      setNextCursor(page.next_cursor);
      setError(null);
      const current = selectedRef.current;
      if (current) {
        const updated = page.items.find((item) => item.id === current.id);
        if (updated) {
          setSelected(updated);
          selectedRef.current = updated;
          if (
            updated.status !== current.status ||
            updated.updated_at !== current.updated_at
          ) {
            setStepperOpen(false);
            setTimeline(null);
            setStepIndex(0);
          }
        }
        try {
          const nextAttempts = await fetchAttempts(apiKey, current.id);
          if (gen !== requestGen.current || selectedRef.current?.id !== current.id) {
            return;
          }
          setAttempts(nextAttempts);
        } catch {
          if (gen !== requestGen.current || selectedRef.current?.id !== current.id) {
            return;
          }
          setSelected(null);
          selectedRef.current = null;
          setAttempts([]);
        }
      }
    } catch (err) {
      if (gen !== requestGen.current) {
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load dashboard data");
    }
  }, [apiKey, currentCursor, statusFilter]);

  useEffect(() => {
    void refreshHealth();
  }, [refreshHealth]);

  useEffect(() => {
    void refreshData();
  }, [refreshData]);

  useEffect(() => {
    if (!autoRefresh) {
      return;
    }
    const timer = window.setInterval(() => {
      void refreshHealth();
      void refreshData();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [autoRefresh, refreshData, refreshHealth]);

  async function bootstrapTenant() {
    setBusy(true);
    setError(null);
    try {
      const tenant = await createTenant(`dashboard-${Date.now()}`, 1000);
      await createEndpoint(tenant.api_key, receiverUrl);
      persistKey(tenant.api_key);
      setNotice(`Bootstrapped ${tenant.name}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Bootstrap failed");
    } finally {
      setBusy(false);
    }
  }

  async function inspect(delivery: Delivery) {
    if (!apiKey) {
      return;
    }
    setSelected(delivery);
    selectedRef.current = delivery;
    setAttempts([]);
    setStepperOpen(false);
    setTimeline(null);
    setStepIndex(0);
    try {
      const nextAttempts = await fetchAttempts(apiKey, delivery.id);
      if (selectedRef.current?.id !== delivery.id) {
        return;
      }
      setAttempts(nextAttempts);
    } catch (err) {
      if (selectedRef.current?.id !== delivery.id) {
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load attempts");
    }
  }

  async function openStepper(delivery: Delivery) {
    if (!apiKey) {
      return;
    }
    try {
      const nextTimeline = await fetchTimeline(apiKey, delivery.id);
      const current = selectedRef.current;
      if (!current || current.id !== delivery.id || !isFinished(current.status)) {
        return;
      }
      setTimeline(nextTimeline);
      setStepIndex(0);
      setStepperOpen(true);
    } catch (err) {
      if (selectedRef.current?.id !== delivery.id) {
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load timeline");
    }
  }

  async function replay(delivery: Delivery) {
    if (!apiKey) {
      return;
    }
    setBusy(true);
    try {
      await replayDelivery(apiKey, delivery.id);
      setNotice(`Replayed ${delivery.id}`);
      await refreshData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Replay failed");
    } finally {
      setBusy(false);
    }
  }

  async function submitEvent() {
    if (!apiKey) {
      setError("Set an API key or bootstrap a local tenant first.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const payload = JSON.parse(payloadText) as Record<string, unknown>;
      const result = await sendEvent(apiKey, eventType, payload, idempotencyKey);
      setNotice(
        result.duplicate
          ? `Duplicate key · existing event ${result.event_id}`
          : `Accepted event ${result.event_id} · ${result.delivery_ids.length} deliveries`,
      );
      setCursorStack([null]);
      await refreshData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send event");
    } finally {
      setBusy(false);
    }
  }

  const latency = metrics
    ? `${formatMs(metrics.latency_ms.p50)} / ${formatMs(metrics.latency_ms.p95)} / ${formatMs(metrics.latency_ms.p99)}`
    : "—";

  return (
    <div className="app">
      <header className="header">
        <div className="brand">
          <strong>Tether</strong>
          <span className={`health health-${health}`}>{health}</span>
        </div>
        <div className="header-tools">
          <input
            className="mono key-input"
            value={apiKeyDraft}
            onChange={(event) => setApiKeyDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                persistKey(apiKeyDraft.trim());
              }
            }}
            placeholder="API key"
            spellCheck={false}
            aria-label="API key"
          />
          <button type="button" onClick={() => persistKey(apiKeyDraft.trim())}>
            Use key
          </button>
          <button type="button" className="primary" disabled={busy} onClick={() => void bootstrapTenant()}>
            Bootstrap
          </button>
          <label className="toggle">
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(event) => setAutoRefresh(event.target.checked)}
            />
            Auto-refresh
          </label>
        </div>
      </header>

      {error ? <div className="banner error">{error}</div> : null}
      {notice ? <div className="banner">{notice}</div> : null}

      <section className="metrics" aria-label="Metrics">
        <div>
          <span>Pending</span>
          <strong className="mono">{metrics?.queue_depth ?? "—"}</strong>
        </div>
        <div>
          <span>In flight</span>
          <strong className="mono">{metrics?.in_flight ?? "—"}</strong>
        </div>
        <div>
          <span>Dead letter</span>
          <strong className="mono">{metrics?.dead_letter ?? "—"}</strong>
        </div>
        <div>
          <span>Success</span>
          <strong className="mono">{metrics ? formatRate(metrics.success_rate) : "—"}</strong>
        </div>
        <div className="metrics-latency">
          <span>p50 / p95 / p99</span>
          <strong className="mono">{latency}</strong>
        </div>
      </section>

      <div className="toolbar">
        <nav className="filters" aria-label="Status filter">
          {STATUS_FILTERS.map((status) => (
            <button
              key={status.value}
              type="button"
              className={statusFilter === status.value ? "tab active" : "tab"}
              onClick={() => {
                setStatusFilter(status.value);
                setCursorStack([null]);
              }}
            >
              {status.label}
            </button>
          ))}
        </nav>
        <button type="button" onClick={() => setSendOpen((open) => !open)}>
          {sendOpen ? "Hide send event" : "Send test event"}
        </button>
      </div>

      {sendOpen ? (
        <section className="send-panel">
          <div className="send-grid">
            <label>
              Event type
              <input value={eventType} onChange={(event) => setEventType(event.target.value)} />
            </label>
            <label>
              Idempotency key
              <input
                className="mono"
                value={idempotencyKey}
                onChange={(event) => setIdempotencyKey(event.target.value)}
              />
            </label>
            <label>
              Receiver URL
              <input
                className="mono"
                value={receiverUrl}
                onChange={(event) => setReceiverUrl(event.target.value)}
                spellCheck={false}
              />
            </label>
          </div>
          <label>
            Payload
            <textarea
              className="mono"
              rows={5}
              value={payloadText}
              onChange={(event) => setPayloadText(event.target.value)}
            />
          </label>
          <div className="actions">
            <button type="button" className="primary" disabled={busy} onClick={() => void submitEvent()}>
              Send
            </button>
            <button type="button" disabled={busy} onClick={() => void submitEvent()}>
              Replay same key
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => setIdempotencyKey(`demo-${crypto.randomUUID().slice(0, 8)}`)}
            >
              New key
            </button>
          </div>
        </section>
      ) : null}

      <section className={selected ? "workspace split" : "workspace"}>
        <div className="table-pane">
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Delivery ID</th>
                  <th>Status</th>
                  <th>Attempts</th>
                  <th>Last HTTP</th>
                  <th>Updated</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {deliveries.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="empty">
                      {apiKey ? "No deliveries for this filter." : "Set an API key or bootstrap a tenant."}
                    </td>
                  </tr>
                ) : (
                  deliveries.map((delivery) => (
                    <tr
                      key={delivery.id}
                      className={selected?.id === delivery.id ? "selected" : undefined}
                      onClick={() => void inspect(delivery)}
                    >
                      <td className="mono">{delivery.id}</td>
                      <td>
                        <span className={`status status-${delivery.status}`}>
                          <i />
                          {statusLabel(delivery.status)}
                        </span>
                      </td>
                      <td className="mono">
                        {delivery.attempt_count}/{delivery.max_attempts}
                      </td>
                      <td className="mono">{delivery.last_http_status ?? "—"}</td>
                      <td className="mono">{formatTime(delivery.updated_at)}</td>
                      <td>
                        {delivery.status === "dead_letter" ? (
                          <button
                            type="button"
                            disabled={busy}
                            onClick={(event) => {
                              event.stopPropagation();
                              void replay(delivery);
                            }}
                          >
                            Replay
                          </button>
                        ) : null}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
          <div className="pager">
            <button
              type="button"
              disabled={cursorStack.length === 1}
              onClick={() => setCursorStack((stack) => stack.slice(0, -1))}
            >
              Previous
            </button>
            <button
              type="button"
              disabled={!nextCursor}
              onClick={() => {
                if (nextCursor) {
                  setCursorStack((stack) => [...stack, nextCursor]);
                }
              }}
            >
              Next
            </button>
          </div>
        </div>

        {selected ? (
          <aside className="inspector">
            <div className="inspector-head">
              <h2>Delivery</h2>
              <button
                type="button"
                onClick={() => {
                  setSelected(null);
                  selectedRef.current = null;
                  setAttempts([]);
                  setStepperOpen(false);
                  setTimeline(null);
                }}
              >
                Close
              </button>
            </div>
            <dl className="meta">
              <div>
                <dt>ID</dt>
                <dd className="mono">{selected.id}</dd>
              </div>
              <div>
                <dt>Event</dt>
                <dd className="mono">{selected.event_id}</dd>
              </div>
              <div>
                <dt>Status</dt>
                <dd>
                  <span className={`status status-${selected.status}`}>
                    <i />
                    {statusLabel(selected.status)}
                  </span>
                </dd>
              </div>
              <div>
                <dt>Attempts</dt>
                <dd className="mono">
                  {selected.attempt_count}/{selected.max_attempts}
                </dd>
              </div>
              <div>
                <dt>Last HTTP</dt>
                <dd className="mono">{selected.last_http_status ?? "—"}</dd>
              </div>
              <div>
                <dt>Updated</dt>
                <dd className="mono">{formatTime(selected.updated_at)}</dd>
              </div>
            </dl>
            {selected.status === "dead_letter" ? (
              <button type="button" className="primary" disabled={busy} onClick={() => void replay(selected)}>
                Replay
              </button>
            ) : null}
            {isFinished(selected.status) && !stepperOpen ? (
              <button type="button" onClick={() => void openStepper(selected)}>
                Step through
              </button>
            ) : null}
            {stepperOpen && timeline && isFinished(selected.status) ? (
              <div className="stepper">
                <div className="stepper-head">
                  <h3>
                    Step {stepIndex + 1} of {timeline.steps.length}
                  </h3>
                  <span className="muted">{timeline.source}</span>
                </div>
                {timeline.source === "recorded" && timeline.steps[0]?.kind === "replayed" ? (
                  <p className="muted">timeline starts at replay</p>
                ) : null}
                <div className="actions">
                  <button
                    type="button"
                    disabled={stepIndex === 0}
                    onClick={() => setStepIndex((index) => Math.max(0, index - 1))}
                  >
                    Previous
                  </button>
                  <button
                    type="button"
                    disabled={stepIndex >= timeline.steps.length - 1}
                    onClick={() =>
                      setStepIndex((index) => Math.min(timeline.steps.length - 1, index + 1))
                    }
                  >
                    Next
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setStepperOpen(false);
                    }}
                  >
                    Show attempts
                  </button>
                </div>
                <div className="stage-bar" aria-label="Message location">
                  {STAGES.map((stage) => (
                    <span
                      key={stage}
                      className={timeline.steps[stepIndex]?.location === stage ? "stage active" : "stage"}
                    >
                      {locationLabel(stage)}
                    </span>
                  ))}
                </div>
                {timeline.steps[stepIndex] ? (
                  <dl className="meta">
                    <div>
                      <dt>Where</dt>
                      <dd>{locationLabel(timeline.steps[stepIndex].location)}</dd>
                    </div>
                    <div>
                      <dt>Blocking</dt>
                      <dd>{blockerLabel(timeline.steps[stepIndex].blocker)}</dd>
                    </div>
                    <div>
                      <dt>Tether</dt>
                      <dd>{timeline.steps[stepIndex].action}</dd>
                    </div>
                    <div>
                      <dt>Time</dt>
                      <dd className="mono">{formatTime(timeline.steps[stepIndex].occurred_at)}</dd>
                    </div>
                    {timeline.steps[stepIndex].inferred ? (
                      <div>
                        <dt>Source</dt>
                        <dd>inferred</dd>
                      </div>
                    ) : null}
                    {timeline.steps[stepIndex].detail.http_status != null ||
                    timeline.steps[stepIndex].detail.latency_ms != null ||
                    timeline.steps[stepIndex].detail.error ? (
                      <div>
                        <dt>Attempt</dt>
                        <dd className="mono wrap">
                          {[
                            timeline.steps[stepIndex].detail.http_status != null
                              ? `HTTP ${String(timeline.steps[stepIndex].detail.http_status)}`
                              : null,
                            typeof timeline.steps[stepIndex].detail.latency_ms === "number"
                              ? formatMs(timeline.steps[stepIndex].detail.latency_ms as number)
                              : null,
                            timeline.steps[stepIndex].detail.error
                              ? String(timeline.steps[stepIndex].detail.error)
                              : null,
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                        </dd>
                      </div>
                    ) : null}
                  </dl>
                ) : (
                  <p className="empty">No timeline steps.</p>
                )}
              </div>
            ) : (
              <>
                <h3>Attempts</h3>
                {attempts.length === 0 ? (
                  <p className="empty">No attempts recorded.</p>
                ) : (
                  <table>
                    <thead>
                      <tr>
                        <th>#</th>
                        <th>HTTP</th>
                        <th>Latency</th>
                        <th>Time</th>
                        <th>Result</th>
                      </tr>
                    </thead>
                    <tbody>
                      {attempts.map((attempt) => (
                        <tr key={attempt.id}>
                          <td className="mono">{attempt.attempt_number}</td>
                          <td className="mono">{attempt.http_status ?? "—"}</td>
                          <td className="mono">{formatMs(attempt.latency_ms)}</td>
                          <td className="mono">{formatTime(attempt.created_at)}</td>
                          <td className="mono wrap">{attempt.error || attempt.response_snippet || "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </>
            )}
          </aside>
        ) : null}
      </section>
    </div>
  );
}
