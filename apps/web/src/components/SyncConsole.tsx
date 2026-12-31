import { useEffect, useState } from "react";
import { api } from "../api";
import type { AuthState, CorpusSamplesResponse, HealthzResponse, MetricsSnapshot } from "../types";

interface LogEntry {
  ts: string;
  action: string;
  result: unknown;
}

export function SyncConsole({
  health,
  auth,
  onMutated,
}: {
  health: HealthzResponse | null;
  auth: AuthState;
  onMutated?: () => void;
}) {
  const [metrics, setMetrics] = useState<MetricsSnapshot | null>(null);
  const [samples, setSamples] = useState<CorpusSamplesResponse | null>(null);
  const [deleteDocId, setDeleteDocId] = useState("temp-console-doc");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [logs, setLogs] = useState<LogEntry[]>([]);

  const isJwtMode = auth.mode === "jwt";
  const roles = auth.claims?.roles ?? [];
  const canAdmin = !isJwtMode || roles.includes("admin");
  const canWrite = !isJwtMode || roles.includes("admin") || roles.includes("sync");
  const samplesEnabled = health?.dev_samples_enabled !== false;

  async function refresh() {
    setError(null);
    try {
      const m = await api.metrics();
      setMetrics(m);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }

    if (canAdmin && samplesEnabled) {
      try {
        const s = await api.corpusSamples();
        setSamples(s);
      } catch (err) {
        setSamples(null);
        setError(err instanceof Error ? err.message : String(err));
      }
    } else {
      setSamples(null);
    }
  }

  useEffect(() => {
    void refresh();
  }, [auth.token, auth.mode, canAdmin, samplesEnabled]);

  function appendLog(action: string, result: unknown) {
    setLogs((prev) => [{ ts: new Date().toLocaleTimeString(), action, result }, ...prev.slice(0, 14)]);
  }

  async function runAction(label: string, fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      const res = await fn();
      appendLog(label, res);
      await refresh();
      onMutated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const tenantId = samples?.tenant_id || "acme-corp";

  return (
    <div data-testid="view-sync">
      <div className="card">
        <div className="card-header">
          <h2>Live Gateway Metrics &amp; Active Backends</h2>
          <button type="button" className="btn" onClick={() => void refresh()} disabled={busy}>
            Refresh Metrics
          </button>
        </div>

        <div className="badge-row" style={{ marginBottom: 14 }}>
          <span className="badge info">event_bus: {metrics?.event_bus_backend || health?.event_bus_backend || "memory"}</span>
          <span className="badge info">
            vector: {health?.engine_backends?.vector_store?.backend || metrics?.backends?.vector_store?.backend || "memory"}
          </span>
          <span className="badge info">
            graph: {health?.engine_backends?.graph_store?.backend || metrics?.backends?.graph_store?.backend || "memory"}
          </span>
          <span className="badge purple">
            reranker: {health?.engine_backends?.reranker?.backend || metrics?.backends?.reranker?.backend || "deterministic"}
            {health?.engine_backends?.reranker?.model ? ` (${health.engine_backends.reranker.model})` : ""}
          </span>
        </div>

        <div className="grid-4" data-testid="sync-metrics-grid">
          <div className="kpi-card">
            <div className="kpi-label">Total Queries</div>
            <div className="kpi-value">{metrics?.total_queries ?? 0}</div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">Abstained</div>
            <div className="kpi-value">{metrics?.abstained_queries ?? 0}</div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">Latency P50 / P95</div>
            <div className="kpi-value" style={{ fontSize: 17 }}>
              {(metrics?.p50_latency_ms ?? 0).toFixed(1)} / {(metrics?.p95_latency_ms ?? 0).toFixed(1)} ms
            </div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">DLQ Size</div>
            <div
              className="kpi-value"
              style={{ color: (metrics?.dlq_size ?? 0) === 0 ? "var(--green)" : "var(--red)" }}
            >
              {metrics?.dlq_size ?? 0}
            </div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">Sync Published</div>
            <div className="kpi-value">{metrics?.sync_events_published ?? 0}</div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">Sync Applied</div>
            <div className="kpi-value">{metrics?.sync_events_applied ?? 0}</div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">Dedup Skipped</div>
            <div className="kpi-value">{metrics?.sync_dedup_skipped ?? 0}</div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">Consumer Offset</div>
            <div className="kpi-value">{metrics?.consumer_offset ?? 0}</div>
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h2>Incremental Sync &amp; Idempotency Actions</h2>
          <span className="muted">
            Loaded sample corpus:{" "}
            {samples
              ? `${samples.documents.length} docs, ${samples.ontology_terms?.length ?? 0} ontology terms (${tenantId})`
              : !canAdmin
                ? "admin role required"
                : !samplesEnabled
                  ? "dev samples disabled"
                  : "loading..."}
          </span>
        </div>

        {isJwtMode && !canWrite && (
          <div className="alert warn" data-testid="sync-rbac-notice">
            Active persona <strong>{auth.persona}</strong> has roles [{roles.join(", ") || "none"}]. Switch to{" "}
            <strong>admin</strong> in the top bar for ingest, reconcile, ontology, and sample corpus actions.
          </div>
        )}

        {error && <div className="alert err">{error}</div>}

        <div className="btn-row" style={{ marginBottom: 14 }}>
          <button
            type="button"
            className="btn primary"
            data-testid="btn-ingest-10"
            disabled={busy || !samples}
            onClick={() =>
              void runAction("Ingest First 10 Sample Docs (+ Ontology)", async () => {
                const terms = samples!.ontology_terms ?? [];
                const ontology = terms.length > 0 ? await api.registerOntology(tenantId, terms) : null;
                const ingest = await api.ingestBatch(samples!.documents.slice(0, 10));
                return {
                  ...ingest,
                  ontology_terms_registered: Number(ontology?.count ?? 0),
                  ontology,
                };
              })
            }
          >
            Ingest 10 Sample Docs
          </button>

          <button
            type="button"
            className="btn"
            data-testid="btn-repeat-ingest"
            disabled={busy || !samples}
            onClick={() =>
              void runAction("Repeat Ingest (Dedup Check)", () => api.ingestBatch(samples!.documents.slice(0, 10)))
            }
          >
            Repeat Ingest (Dedup)
          </button>

          <button
            type="button"
            className="btn primary"
            data-testid="btn-double-reconcile"
            disabled={busy || !samples}
            onClick={() =>
              void runAction("Double Reconcile (21 Docs + Ontology)", async () => {
                const terms = samples!.ontology_terms ?? [];
                const ontology = terms.length > 0 ? await api.registerOntology(tenantId, terms) : null;
                const pass1 = await api.reconcile(tenantId, samples!.documents);
                const pass2 = await api.reconcile(tenantId, samples!.documents);
                return {
                  ontology_terms_registered: Number(ontology?.count ?? 0),
                  ontology,
                  pass1,
                  pass2,
                };
              })
            }
          >
            Run Double Reconcile
          </button>
        </div>

        <div className="btn-row">
          <input
            type="text"
            value={deleteDocId}
            onChange={(e) => setDeleteDocId(e.target.value)}
            placeholder="doc_id to ingest/delete"
            style={{ width: 220 }}
          />
          <button
            type="button"
            className="btn"
            disabled={busy || !deleteDocId.trim()}
            onClick={() =>
              void runAction(`Ingest Ephemeral Doc (${deleteDocId})`, () =>
                api.ingestBatch([
                  {
                    doc_id: deleteDocId.trim(),
                    doc_family: deleteDocId.trim(),
                    source: "web-console",
                    tenant_id: tenantId,
                    acl_scopes: ["engineering"],
                    version: "v1.0",
                    effective_at: "2026-05-01T00:00:00Z",
                    raw_content: `# ${deleteDocId.trim()}\nConsole test note \`ERR_CONSOLE_202\` verifies delete propagation.`,
                  },
                ]),
              )
            }
          >
            Ingest Temp Doc
          </button>
          <button
            type="button"
            className="btn danger"
            data-testid="btn-delete-doc"
            disabled={busy || !deleteDocId.trim()}
            onClick={() =>
              void runAction(`Delete Doc (${deleteDocId})`, () => api.deleteDoc(tenantId, deleteDocId.trim()))
            }
          >
            Delete Doc
          </button>
        </div>
      </div>

      <div className="card" data-testid="sync-log-card">
        <div className="card-header">
          <h3>Sync Operation Log</h3>
        </div>
        {logs.length === 0 ? (
          <div className="muted">Trigger an ingest, reconcile, or delete action above to inspect live Gateway responses.</div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {logs.map((entry, idx) => (
              <div key={`${entry.ts}-${idx}`}>
                <div style={{ marginBottom: 4 }}>
                  <span className="badge info">{entry.ts}</span>{" "}
                  <strong>{entry.action}</strong>
                </div>
                <pre className="log-pre">{JSON.stringify(entry.result, null, 2)}</pre>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
