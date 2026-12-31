import { useEffect, useState } from "react";
import { api } from "../api";
import type { AuthState, KnowledgeBase, QueryResponse } from "../types";

interface PresetQuery {
  id: string;
  label: string;
  query: string;
  tenant_id: string;
  acl_scopes: string;
  include_deprecated?: boolean;
}

const PRESETS: PresetQuery[] = [
  {
    id: "v2-policy",
    label: "V2 Policy",
    query: "How many days must production audit logs be retained under the current Data Retention Policy?",
    tenant_id: "acme-corp",
    acl_scopes: "engineering, support",
  },
  {
    id: "multi-hop",
    label: "Multi-Hop Graph",
    query: "What HSM quorum requirement does OrderGateway transitively depend on through TokenVault?",
    tenant_id: "acme-corp",
    acl_scopes: "engineering",
  },
  {
    id: "conflict",
    label: "Conflict Pair",
    query: "What is the external vendor VPN timeout policy?",
    tenant_id: "acme-corp",
    acl_scopes: "engineering, security",
  },
  {
    id: "unauth-acl",
    label: "Unauthorized ACL",
    query: "What is the acquisition price in Project Horizon?",
    tenant_id: "acme-corp",
    acl_scopes: "engineering, support",
  },
  {
    id: "unanswerable",
    label: "Unanswerable",
    query: "How do I fix ERR_QUANTUM_777 in the satellite cafeteria?",
    tenant_id: "acme-corp",
    acl_scopes: "engineering",
  },
];

const STAGE_COLORS: Array<{ key: keyof QueryResponse["latency_ms"]; label: string; color: string }> = [
  { key: "bm25_ms", label: "BM25", color: "#38bdf8" },
  { key: "vector_ms", label: "Vector", color: "#14b8a6" },
  { key: "graph_ms", label: "Graph", color: "#a78bfa" },
  { key: "fusion_ms", label: "RRF", color: "#f59e0b" },
  { key: "rerank_ms", label: "Rerank", color: "#ec4899" },
  { key: "generation_ms", label: "Gen", color: "#22c55e" },
];

export function RetrievalWorkbench({
  auth,
  refreshKey = 0,
  onQueryComplete,
}: {
  auth: AuthState;
  refreshKey?: number;
  onQueryComplete?: () => void;
}) {
  const isJwtMode = auth.mode === "jwt";
  const jwtTenant = auth.claims?.tenant_id || "";
  const jwtScopes = auth.claims?.acl_scopes || [];
  const jwtRoles = auth.claims?.roles || [];

  const [tenantId, setTenantId] = useState(isJwtMode && jwtTenant ? jwtTenant : "acme-corp");
  const [aclScopesText, setAclScopesText] = useState(
    isJwtMode && jwtScopes.length > 0 ? jwtScopes.join(", ") : "engineering, support",
  );
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [selectedKbId, setSelectedKbId] = useState<string>("");
  const [queryText, setQueryText] = useState(PRESETS[0].query);
  const [enableBm25, setEnableBm25] = useState(true);
  const [enableVector, setEnableVector] = useState(true);
  const [enableGraph, setEnableGraph] = useState(true);
  const [enableRerank, setEnableRerank] = useState(true);
  const [includeDeprecated, setIncludeDeprecated] = useState(false);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<QueryResponse | null>(null);

  useEffect(() => {
    if (isJwtMode && auth.claims) {
      if (auth.claims.tenant_id) {
        setTenantId(auth.claims.tenant_id);
      }
      if (auth.claims.acl_scopes) {
        setAclScopesText(auth.claims.acl_scopes.join(", "));
      }
    }
  }, [isJwtMode, auth.token, auth.claims]);

  useEffect(() => {
    const activeTenant = (isJwtMode && jwtTenant ? jwtTenant : tenantId).trim();
    if (!activeTenant) return;
    let cancelled = false;
    api
      .listKBs(activeTenant)
      .then((res) => {
        if (!cancelled) {
          const list = res.knowledge_bases || [];
          setKbs(list);
          if (selectedKbId && !list.some((k) => k.kb_id === selectedKbId)) {
            setSelectedKbId("");
          }
        }
      })
      .catch(() => {
        if (!cancelled) setKbs([]);
      });
    return () => {
      cancelled = true;
    };
  }, [isJwtMode, jwtTenant, tenantId, auth.token, refreshKey]);

  async function runQuery(overrides?: Partial<{ query: string; tenant_id: string; acl_scopes: string; include_deprecated: boolean }>) {
    const q = (overrides?.query ?? queryText).trim();
    const t = (isJwtMode && jwtTenant ? jwtTenant : (overrides?.tenant_id ?? tenantId)).trim();
    const scopesRaw = isJwtMode ? jwtScopes.join(", ") : (overrides?.acl_scopes ?? aclScopesText);
    const scopes = scopesRaw
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const incDep = overrides?.include_deprecated ?? includeDeprecated;

    if (!q || !t || (!isJwtMode && scopes.length === 0)) {
      setError("Please provide query, tenant_id, and at least one ACL scope.");
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const resp = await api.query(
        {
          query: q,
          tenant_id: t,
          acl_scopes: scopes,
          kb_ids: selectedKbId ? [selectedKbId] : undefined,
          top_k: 5,
          enable_bm25: enableBm25,
          enable_vector: enableVector,
          enable_graph: enableGraph,
          enable_rerank: enableRerank,
          include_deprecated: incDep,
        },
        t,
      );
      setResult(resp);
      onQueryComplete?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }

  function applyPreset(preset: PresetQuery) {
    if (!isJwtMode) {
      setTenantId(preset.tenant_id);
      setAclScopesText(preset.acl_scopes);
    }
    setQueryText(preset.query);
    setIncludeDeprecated(Boolean(preset.include_deprecated));
    void runQuery({
      query: preset.query,
      tenant_id: isJwtMode && jwtTenant ? jwtTenant : preset.tenant_id,
      acl_scopes: isJwtMode ? jwtScopes.join(", ") : preset.acl_scopes,
      include_deprecated: Boolean(preset.include_deprecated),
    });
  }

  const stageTotal = result
    ? STAGE_COLORS.reduce((acc, s) => acc + Math.max(0, Number(result.latency_ms[s.key] ?? 0)), 0)
    : 0;

  return (
    <div data-testid="view-workbench">
      <div className="card">
        <div className="card-header">
          <h2>Retrieval &amp; Grounding Workbench</h2>
          <div className="btn-row">
            {PRESETS.map((p) => (
              <button
                key={p.id}
                type="button"
                className="btn"
                data-testid={`preset-${p.id}`}
                onClick={() => applyPreset(p)}
                disabled={loading}
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>

        {isJwtMode && (
          <div className="alert ok" data-testid="workbench-jwt-claims">
            <strong>Verified JWT Identity ({auth.persona}):</strong>{" "}
            <span className="mono">tenant_id={jwtTenant || "none"}</span> ·{" "}
            <span className="mono">acl_scopes=[{jwtScopes.join(", ")}]</span> ·{" "}
            <span className="mono">roles=[{jwtRoles.join(", ")}]</span>
            <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
              In JWT mode, tenant_id and acl_scopes are enforced server-side from the signed token. Switch personas in the top bar to test RBAC &amp; ACL boundaries.
            </div>
          </div>
        )}

        <div className="form-grid-3">
          <label className="field">
            Tenant ID {isJwtMode ? "(from signed JWT)" : ""}
            <input
              type="text"
              data-testid="input-tenant-id"
              value={tenantId}
              readOnly={isJwtMode}
              onChange={(e) => setTenantId(e.target.value)}
            />
          </label>
          <label className="field">
            ACL Scopes {isJwtMode ? "(from signed JWT)" : "(comma-separated)"}
            <input
              type="text"
              data-testid="input-acl-scopes"
              value={aclScopesText}
              readOnly={isJwtMode}
              onChange={(e) => setAclScopesText(e.target.value)}
            />
          </label>
          <label className="field">
            Knowledge Base Scope
            <select
              data-testid="select-query-kb"
              value={selectedKbId}
              onChange={(e) => setSelectedKbId(e.target.value)}
            >
              <option value="">All Knowledge Bases</option>
              {kbs.map((kb) => (
                <option key={kb.kb_id} value={kb.kb_id}>
                  {kb.name} ({kb.kb_id} · {kb.doc_count} docs)
                </option>
              ))}
            </select>
          </label>
        </div>

        <label className="field">
          Query
          <textarea
            data-testid="input-query"
            value={queryText}
            onChange={(e) => setQueryText(e.target.value)}
          />
        </label>

        <div className="toggle-row">
          <label className="toggle-item">
            <input type="checkbox" checked={enableBm25} onChange={(e) => setEnableBm25(e.target.checked)} />
            BM25
          </label>
          <label className="toggle-item">
            <input type="checkbox" checked={enableVector} onChange={(e) => setEnableVector(e.target.checked)} />
            Vector
          </label>
          <label className="toggle-item">
            <input type="checkbox" checked={enableGraph} onChange={(e) => setEnableGraph(e.target.checked)} />
            Graph (1–2 hop)
          </label>
          <label className="toggle-item">
            <input type="checkbox" checked={enableRerank} onChange={(e) => setEnableRerank(e.target.checked)} />
            Cross-Encoder Rerank
          </label>
          <label className="toggle-item">
            <input
              type="checkbox"
              checked={includeDeprecated}
              onChange={(e) => setIncludeDeprecated(e.target.checked)}
            />
            Include Deprecated
          </label>
        </div>

        <div className="btn-row">
          <button
            type="button"
            className="btn primary"
            data-testid="btn-run-query"
            onClick={() => void runQuery()}
            disabled={loading}
          >
            {loading ? "Running Query..." : "Run Hybrid Query"}
          </button>
        </div>
      </div>

      {error && (
        <div className="alert err" data-testid="query-error">
          {error}
        </div>
      )}

      {result && (
        <>
          <div className="card" data-testid="query-result-card">
            <div className="card-header">
              <h2>Grounded Output</h2>
              <div className="badge-row">
                {result.abstained ? (
                  <span className="badge err" data-testid="abstention-badge">
                    ABSTAINED: {result.abstention_reason || "abstention_gate"}
                  </span>
                ) : (
                  <span className="badge ok" data-testid="grounded-badge">
                    GROUNDED
                  </span>
                )}
                <span className="badge info">confidence: {result.confidence.toFixed(3)}</span>
                {result.generation_mode && (
                  <span
                    className={`badge ${
                      result.generation_mode === "llm_grounded"
                        ? "ok"
                        : result.generation_mode === "extractive_fallback"
                          ? "warn"
                          : "purple"
                    }`}
                    data-testid="generation-mode-badge"
                    title={result.fallback_reason ? `Fallback reason: ${result.fallback_reason}` : undefined}
                  >
                    gen: {result.generation_mode}
                    {result.generator_model ? ` (${result.generator_model})` : ""}
                  </span>
                )}
                <span className="badge">gateway: {(result.latency_ms.gateway_ms ?? result.latency_ms.total_ms).toFixed(2)} ms</span>
              </div>
            </div>

            {result.generation_mode === "extractive_fallback" && result.fallback_reason && (
              <div className="alert warn" data-testid="fallback-warning-banner">
                <strong>Citation Guardrail Fallback:</strong> Returned verified extractive answer ({result.fallback_reason}).
              </div>
            )}

            {result.conflict_warnings.length > 0 && (
              <div className="alert warn" data-testid="conflict-warning-banner">
                <strong>Policy Conflict Warning:</strong>{" "}
                {result.conflict_warnings.join(" | ")}
              </div>
            )}

            <div className="answer-box" data-testid="answer-text">
              {result.answer}
            </div>

            {result.citations.length > 0 && (
              <div style={{ marginTop: 14 }}>
                <h3 style={{ marginBottom: 8 }}>Inline Traceable Citations ({result.citations.length})</h3>
                <div className="badge-row" data-testid="citations-list">
                  {result.citations.map((c) => (
                    <span key={c.chunk_id} className="badge info">
                      {c.tag} ({c.lifecycle_status}, {c.score.toFixed(3)})
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>

          <div className="card" data-testid="latency-breakdown-card">
            <div className="card-header">
              <h3>Stage Latency Breakdown</h3>
              <span className="mono muted">
                engine={result.latency_ms.total_ms.toFixed(2)}ms · gateway={(result.latency_ms.gateway_ms ?? 0).toFixed(2)}ms
              </span>
            </div>
            <div className="latency-bar" aria-label="Stage latency breakdown bar">
              {STAGE_COLORS.map((stage) => {
                const val = Math.max(0, Number(result.latency_ms[stage.key] ?? 0));
                const pct = stageTotal > 0 ? Math.max(val > 0 ? 3 : 0, (val / stageTotal) * 100) : 0;
                return (
                  <div
                    key={stage.key}
                    title={`${stage.label}: ${val.toFixed(3)} ms`}
                    style={{ width: `${pct}%`, background: stage.color }}
                  />
                );
              })}
            </div>
            <div className="latency-legend">
              {STAGE_COLORS.map((stage) => (
                <span key={stage.key}>
                  <span className="legend-dot" style={{ background: stage.color }} />
                  {stage.label}: {Number(result.latency_ms[stage.key] ?? 0).toFixed(2)}ms
                </span>
              ))}
              <span>
                <span className="legend-dot" style={{ background: "#64748b" }} />
                Gateway: {Number(result.latency_ms.gateway_ms ?? 0).toFixed(2)}ms
              </span>
            </div>
          </div>

          <div className="card">
            <div className="card-header">
              <h3>Retrieved Candidates ({result.retrieved_chunks.length})</h3>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Chunk</th>
                    <th>Status</th>
                    <th>Sources</th>
                    <th className="num">BM25</th>
                    <th className="num">Vector</th>
                    <th className="num">Graph</th>
                    <th className="num">RRF</th>
                    <th className="num">Rerank</th>
                    <th>Graph Paths</th>
                  </tr>
                </thead>
                <tbody>
                  {result.retrieved_chunks.map((rc) => (
                    <tr key={rc.chunk_id}>
                      <td>
                        <div className="mono">
                          {rc.doc_id}@{rc.version}{" "}
                          {rc.kb_id && <span className="badge info" style={{ fontSize: 10, padding: "1px 6px" }}>{rc.kb_id}</span>}
                        </div>
                        <div className="muted" style={{ fontSize: 12 }}>{rc.section_path}</div>
                      </td>
                      <td>
                        <span
                          className={`badge ${
                            rc.lifecycle_status === "active"
                              ? "ok"
                              : rc.lifecycle_status === "conflicted"
                                ? "warn"
                                : "err"
                          }`}
                        >
                          {rc.lifecycle_status}
                        </span>
                      </td>
                      <td className="mono">{rc.sources.join(", ")}</td>
                      <td className="num">{rc.bm25_score.toFixed(3)}</td>
                      <td className="num">{rc.vector_score.toFixed(3)}</td>
                      <td className="num">{rc.graph_score.toFixed(3)}</td>
                      <td className="num">{rc.rrf_score.toFixed(4)}</td>
                      <td className="num">{rc.rerank_score.toFixed(4)}</td>
                      <td className="mono" style={{ fontSize: 11 }}>
                        {rc.graph_paths.slice(0, 2).join("; ") || "—"}
                      </td>
                    </tr>
                  ))}
                  {result.retrieved_chunks.length === 0 && (
                    <tr>
                      <td colSpan={9} className="muted">
                        No authorized chunks returned for this query.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
