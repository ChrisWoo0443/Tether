import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  createEndpoint,
  createTenant,
  fetchAttempts,
  fetchDeliveries,
  fetchHealth,
  fetchMetrics,
  replayDelivery,
  sendEvent,
} from "./api";
import type { Attempt, Delivery, MetricsSummary, StatusFilter } from "./types";

const STORAGE_KEY = "tether.dashboard.apiKey";
const DEFAULT_RECEIVER =
  import.meta.env.VITE_RECEIVER_WEBHOOK_URL ?? "http://127.0.0.1:8081/webhook";

const STATUS_FILTERS: StatusFilter[] = ["all", "pending", "in_flight", "succeeded", "dead_letter"];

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
  return new Date(value).toLocaleString();
}

function shortId(value: string): string {
  return value.slice(0, 8);
}

export default function App() {
  const [apiKey, setApiKey] = useState(() => localStorage.getItem(STORAGE_KEY) ?? "");
  const [apiKeyDraft, setApiKeyDraft] = useState(apiKey);
  const [health, setHealth] = useState<string>("checking");
  const [metrics, setMetrics] = useState<MetricsSummary | null>(null);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [deliveries, setDeliveries] = useState<Delivery[]>([]);
  const [cursorStack, setCursorStack] = useState<(string | null)[]>([null]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [selected, setSelected] = useState<Delivery | null>(null);
  const [attempts, setAttempts] = useState<Attempt[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [receiverUrl, setReceiverUrl] = useState(DEFAULT_RECEIVER);
  const [eventType, setEventType] = useState("order.created");
  const [payloadText, setPayloadText] = useState('{"order_id":"1001","total":42}');
  const [idempotencyKey, setIdempotencyKey] = useState("demo-order-1001");

  const currentCursor = cursorStack[cursorStack.length - 1] ?? null;
  const requestGen = useRef(0);

  const persistKey = (value: string) => {
    requestGen.current += 1;
    setApiKey(value);
    setApiKeyDraft(value);
    setSelected(null);
    setAttempts([]);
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
      setHealth(result.status === "ok" ? "healthy" : "degraded");
    } catch {
      setHealth("unreachable");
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
        fetchDeliveries(apiKey, { status: statusFilter, cursor: currentCursor, limit: 20 }),
      ]);
      if (gen !== requestGen.current) {
        return;
      }
      setMetrics(nextMetrics);
      setDeliveries(page.items);
      setNextCursor(page.next_cursor);
      setError(null);
      if (selected) {
        const updated = page.items.find((item) => item.id === selected.id);
        if (updated) {
          setSelected(updated);
        }
        try {
          const nextAttempts = await fetchAttempts(apiKey, selected.id);
          if (gen !== requestGen.current) {
            return;
          }
          setAttempts(nextAttempts);
        } catch {
          if (gen !== requestGen.current) {
            return;
          }
          setSelected(null);
          setAttempts([]);
        }
      }
    } catch (err) {
      if (gen !== requestGen.current) {
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load dashboard data");
    }
  }, [apiKey, currentCursor, selected, statusFilter]);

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

  const cards = useMemo(
    () => [
      { label: "Queue depth", value: metrics?.queue_depth ?? "—" },
      { label: "In flight", value: metrics?.in_flight ?? "—" },
      { label: "Dead letter", value: metrics?.dead_letter ?? "—" },
      { label: "Success rate", value: metrics ? formatRate(metrics.success_rate) : "—" },
      { label: "p50 latency", value: metrics ? formatMs(metrics.latency_ms.p50) : "—" },
      { label: "p95 latency", value: metrics ? formatMs(metrics.latency_ms.p95) : "—" },
      { label: "p99 latency", value: metrics ? formatMs(metrics.latency_ms.p99) : "—" },
    ],
    [metrics],
  );

  async function bootstrapTenant() {
    setBusy(true);
    setError(null);
    try {
      const tenant = await createTenant(`dashboard-${Date.now()}`, 1000);
      await createEndpoint(tenant.api_key, receiverUrl);
      persistKey(tenant.api_key);
      setNotice(`Bootstrapped tenant ${tenant.name}. API key saved locally.`);
      setCursorStack([null]);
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
    try {
      setAttempts(await fetchAttempts(apiKey, delivery.id));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load attempts");
    }
  }

  async function replay(delivery: Delivery) {
    if (!apiKey) {
      return;
    }
    setBusy(true);
    try {
      await replayDelivery(apiKey, delivery.id);
      setNotice(`Replayed delivery ${shortId(delivery.id)}`);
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
          ? `Duplicate idempotency key returned existing event ${shortId(result.event_id)}`
          : `Accepted event ${shortId(result.event_id)} with ${result.delivery_ids.length} deliveries`,
      );
      setCursorStack([null]);
      await refreshData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send event");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="shell">
      <header className="topbar">
        <div>
          <p className="eyebrow">Tether</p>
          <h1>Delivery operations</h1>
        </div>
        <div className="topbar-meta">
          <span className={`pill health-${health}`}>{health}</span>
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

      <section className="panel auth-panel">
        <div className="auth-grid">
          <label>
            API key
            <input
              value={apiKeyDraft}
              onChange={(event) => setApiKeyDraft(event.target.value)}
              placeholder="hq_..."
              spellCheck={false}
            />
          </label>
          <label>
            Local receiver URL
            <input
              value={receiverUrl}
              onChange={(event) => setReceiverUrl(event.target.value)}
              spellCheck={false}
            />
          </label>
        </div>
        <div className="actions">
          <button type="button" onClick={() => persistKey(apiKeyDraft.trim())}>
            Use API key
          </button>
          <button type="button" className="primary" disabled={busy} onClick={() => void bootstrapTenant()}>
            Bootstrap local tenant
          </button>
        </div>
        <p className="hint">
          Bootstrap creates a tenant and registers the mock receiver. In Docker Compose, set the
          receiver URL to <code>http://receiver:8081/webhook</code> so the worker can reach it.
        </p>
      </section>

      {error ? <div className="banner error">{error}</div> : null}
      {notice ? <div className="banner notice">{notice}</div> : null}

      <section className="cards">
        {cards.map((card) => (
          <article key={card.label} className="card">
            <p>{card.label}</p>
            <strong>{card.value}</strong>
          </article>
        ))}
      </section>

      <section className="layout">
        <div className="panel">
          <div className="panel-head">
            <h2>Deliveries</h2>
            <div className="filters">
              {STATUS_FILTERS.map((status) => (
                <button
                  key={status}
                  type="button"
                  className={statusFilter === status ? "chip active" : "chip"}
                  onClick={() => {
                    setStatusFilter(status);
                    setCursorStack([null]);
                  }}
                >
                  {status}
                </button>
              ))}
            </div>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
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
                      No deliveries for this filter.
                    </td>
                  </tr>
                ) : (
                  deliveries.map((delivery) => (
                    <tr
                      key={delivery.id}
                      className={selected?.id === delivery.id ? "selected" : undefined}
                      onClick={() => void inspect(delivery)}
                    >
                      <td>
                        <code>{shortId(delivery.id)}</code>
                      </td>
                      <td>
                        <span className={`pill status-${delivery.status}`}>{delivery.status}</span>
                      </td>
                      <td>
                        {delivery.attempt_count}/{delivery.max_attempts}
                      </td>
                      <td>{delivery.last_http_status ?? "—"}</td>
                      <td>{formatTime(delivery.updated_at)}</td>
                      <td>
                        {delivery.status === "dead_letter" ? (
                          <button
                            type="button"
                            className="small"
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

        <aside className="panel side">
          <h2>Send test event</h2>
          <label>
            Event type
            <input value={eventType} onChange={(event) => setEventType(event.target.value)} />
          </label>
          <label>
            Idempotency key
            <input
              value={idempotencyKey}
              onChange={(event) => setIdempotencyKey(event.target.value)}
            />
          </label>
          <label>
            Payload JSON
            <textarea
              rows={7}
              value={payloadText}
              onChange={(event) => setPayloadText(event.target.value)}
            />
          </label>
          <div className="actions">
            <button type="button" className="primary" disabled={busy} onClick={() => void submitEvent()}>
              Send event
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

          <h2>Attempt inspector</h2>
          {selected ? (
            <div className="inspector">
              <p>
                Delivery <code>{selected.id}</code>
              </p>
              <p>
                Status <span className={`pill status-${selected.status}`}>{selected.status}</span>
              </p>
              {selected.status === "dead_letter" ? (
                <button type="button" className="primary" disabled={busy} onClick={() => void replay(selected)}>
                  Replay dead letter
                </button>
              ) : null}
              {attempts.length === 0 ? (
                <p className="hint">No attempts recorded yet.</p>
              ) : (
                <ol className="attempts">
                  {attempts.map((attempt) => (
                    <li key={attempt.id}>
                      <div>
                        <strong>#{attempt.attempt_number}</strong> HTTP {attempt.http_status ?? "—"} ·{" "}
                        {formatMs(attempt.latency_ms)}
                      </div>
                      <div className="muted">{formatTime(attempt.created_at)}</div>
                      <pre>{attempt.error || attempt.response_snippet || "—"}</pre>
                    </li>
                  ))}
                </ol>
              )}
            </div>
          ) : (
            <p className="hint">Select a delivery to inspect every attempt.</p>
          )}
        </aside>
      </section>
    </div>
  );
}
