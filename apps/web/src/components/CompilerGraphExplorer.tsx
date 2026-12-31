import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { AuthState, GraphEdge, GraphNode, OverviewResponse } from "../types";

const RELATION_COLORS: Record<string, string> = {
  DEPENDS_ON: "#38bdf8",
  REQUIRES: "#14b8a6",
  BELONGS_TO: "#a78bfa",
  SUPERSEDES: "#f59e0b",
  CONFLICTS_WITH: "#ef4444",
};

const TYPE_COLORS: Record<string, string> = {
  Service: "#0284c7",
  Component: "#0d9488",
  Policy: "#d97706",
  Document: "#475569",
  Identifier: "#7c3aed",
  Entity: "#334155",
};

export function CompilerGraphExplorer({
  auth,
  refreshKey,
}: {
  auth: AuthState;
  refreshKey: number;
}) {
  const isJwtMode = auth.mode === "jwt";
  const jwtTenant = auth.claims?.tenant_id || "";
  const [tenantId, setTenantId] = useState(isJwtMode && jwtTenant ? jwtTenant : "acme-corp");
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filterText, setFilterText] = useState("");
  const [relationFilter, setRelationFilter] = useState("ALL");
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);

  async function loadOverview(tid?: string) {
    setLoading(true);
    setError(null);
    const effectiveTenant = isJwtMode && jwtTenant ? jwtTenant : (tid ?? tenantId);
    try {
      const data = await api.overview(effectiveTenant.trim() || undefined);
      setOverview(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    const nextTenant = isJwtMode && jwtTenant ? jwtTenant : tenantId;
    if (isJwtMode && jwtTenant && jwtTenant !== tenantId) {
      setTenantId(jwtTenant);
    }
    void loadOverview(nextTenant);
  }, [refreshKey, isJwtMode, jwtTenant, auth.token]);

  const filteredEdges: GraphEdge[] = useMemo(() => {
    const edges = overview?.graph.edges ?? [];
    const q = filterText.trim().toLowerCase();
    return edges.filter((e) => {
      if (relationFilter !== "ALL" && e.relation !== relationFilter) return false;
      if (!q) return true;
      return (
        e.source_id.toLowerCase().includes(q) ||
        e.target_id.toLowerCase().includes(q) ||
        e.relation.toLowerCase().includes(q) ||
        e.doc_id.toLowerCase().includes(q)
      );
    });
  }, [overview, filterText, relationFilter]);

  const displayedNodes: GraphNode[] = useMemo(() => {
    const nodes = overview?.graph.nodes ?? [];
    const q = filterText.trim().toLowerCase();
    const edgeEndpoints = new Set<string>();
    for (const e of filteredEdges) {
      edgeEndpoints.add(e.source_id);
      edgeEndpoints.add(e.target_id);
    }
    const matching = nodes.filter((n) => {
      if (relationFilter !== "ALL" && !edgeEndpoints.has(n.entity_id)) return false;
      if (!q) return edgeEndpoints.size === 0 || edgeEndpoints.has(n.entity_id);
      return (
        n.entity_id.toLowerCase().includes(q) ||
        n.name.toLowerCase().includes(q) ||
        n.aliases.some((a) => a.toLowerCase().includes(q)) ||
        edgeEndpoints.has(n.entity_id)
      );
    });
    return matching.slice(0, 28);
  }, [overview, filteredEdges, filterText, relationFilter]);

  // Deterministic radial layout for clean interactive SVG visualization
  const layout = useMemo(() => {
    const width = 920;
    const height = 430;
    const cx = width / 2;
    const cy = height / 2;
    const pos = new Map<string, { x: number; y: number }>();
    const count = Math.max(1, displayedNodes.length);
    displayedNodes.forEach((node, idx) => {
      const ring = idx % 2 === 0 ? 1 : 0.62;
      const angle = (idx / count) * Math.PI * 2 - Math.PI / 2;
      const rx = 340 * ring;
      const ry = 165 * ring;
      pos.set(node.entity_id, {
        x: cx + rx * Math.cos(angle),
        y: cy + ry * Math.sin(angle),
      });
    });
    return { width, height, pos };
  }, [displayedNodes]);

  const visibleSvgEdges = useMemo(
    () => filteredEdges.filter((e) => layout.pos.has(e.source_id) && layout.pos.has(e.target_id)),
    [filteredEdges, layout],
  );

  const selectedNode = useMemo(
    () => (overview?.graph.nodes ?? []).find((n) => n.entity_id === selectedNodeId) || null,
    [overview, selectedNodeId],
  );

  const lifecycle = overview?.lifecycle_counts ?? {};

  return (
    <div data-testid="view-compiler">
      <div className="card">
        <div className="card-header">
          <h2>Knowledge Compiler &amp; Ontology Graph Explorer</h2>
          <div className="btn-row">
            <input
              type="text"
              value={tenantId}
              readOnly={isJwtMode}
              onChange={(e) => setTenantId(e.target.value)}
              placeholder="tenant_id"
              style={{ width: 150 }}
            />
            <button type="button" className="btn primary" onClick={() => void loadOverview()} disabled={loading}>
              {loading ? "Refreshing..." : "Refresh Overview"}
            </button>
          </div>
        </div>

        {error && <div className="alert err">{error}</div>}

        {(overview?.hydrated_docs ?? 0) > 0 && (
          <div className="badge-row" style={{ marginBottom: 12 }} data-testid="hydration-badges">
            <span className="badge ok">hydrated_docs: {overview?.hydrated_docs}</span>
            <span className="badge ok">hydrated_chunks: {overview?.hydrated_chunks}</span>
            <span className="badge info">hydrated_ontology_terms: {overview?.hydrated_ontology_terms ?? 0}</span>
          </div>
        )}

        <div className="grid-4" style={{ marginBottom: 12 }}>
          <div className="kpi-card">
            <div className="kpi-label">Documents / Chunks</div>
            <div className="kpi-value">
              {overview?.corpus.documents ?? 0} / {overview?.corpus.chunks ?? 0}
            </div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">Active / Deprecated / Conflicted</div>
            <div className="kpi-value" style={{ fontSize: 18 }}>
              <span style={{ color: "var(--green)" }}>{lifecycle.active ?? 0}</span> /{" "}
              <span style={{ color: "var(--muted)" }}>{lifecycle.deprecated ?? 0}</span> /{" "}
              <span style={{ color: "var(--amber)" }}>{lifecycle.conflicted ?? 0}</span>
            </div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">Graph Entities</div>
            <div className="kpi-value">{overview?.graph.stats.entities ?? 0}</div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">Typed Relations</div>
            <div className="kpi-value">{overview?.graph.stats.edges ?? 0}</div>
          </div>
        </div>

        <div className="btn-row">
          <input
            type="text"
            value={filterText}
            onChange={(e) => setFilterText(e.target.value)}
            placeholder="Filter entity, alias, relation, or doc_id..."
            style={{ width: 280 }}
          />
          <select value={relationFilter} onChange={(e) => setRelationFilter(e.target.value)}>
            <option value="ALL">All Relations</option>
            <option value="DEPENDS_ON">DEPENDS_ON</option>
            <option value="REQUIRES">REQUIRES</option>
            <option value="BELONGS_TO">BELONGS_TO</option>
            <option value="SUPERSEDES">SUPERSEDES</option>
            <option value="CONFLICTS_WITH">CONFLICTS_WITH</option>
          </select>
          <span className="muted">
            Showing {displayedNodes.length} nodes · {visibleSvgEdges.length} edges
          </span>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h3>Interactive Ontology Graph (Click a node to inspect)</h3>
          <div className="latency-legend">
            {Object.entries(RELATION_COLORS).map(([rel, color]) => (
              <span key={rel}>
                <span className="legend-dot" style={{ background: color }} />
                {rel}
              </span>
            ))}
          </div>
        </div>

        <div className="graph-svg-wrap">
          <svg
            data-testid="ontology-graph-svg"
            viewBox={`0 0 ${layout.width} ${layout.height}`}
            width="100%"
            height="430"
            role="img"
            aria-label="Know AI Ontology Graph"
          >
            <defs>
              <marker id="arrow" viewBox="0 0 10 10" refX="22" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1 L 10 5 L 0 9 z" fill="#64748b" />
              </marker>
            </defs>
            {visibleSvgEdges.map((edge, idx) => {
              const s = layout.pos.get(edge.source_id)!;
              const t = layout.pos.get(edge.target_id)!;
              const color = RELATION_COLORS[edge.relation] || "#64748b";
              const isHighlighted =
                selectedNodeId === edge.source_id || selectedNodeId === edge.target_id;
              return (
                <g key={`${edge.source_id}-${edge.relation}-${edge.target_id}-${idx}`}>
                  <line
                    x1={s.x}
                    y1={s.y}
                    x2={t.x}
                    y2={t.y}
                    stroke={color}
                    strokeWidth={isHighlighted ? 2.5 : 1.4}
                    strokeOpacity={selectedNodeId && !isHighlighted ? 0.2 : 0.78}
                    markerEnd="url(#arrow)"
                  />
                  {isHighlighted && (
                    <text
                      x={(s.x + t.x) / 2}
                      y={(s.y + t.y) / 2 - 4}
                      fill={color}
                      fontSize="10"
                      fontFamily="monospace"
                      textAnchor="middle"
                    >
                      {edge.relation}
                    </text>
                  )}
                </g>
              );
            })}
            {displayedNodes.map((node) => {
              const p = layout.pos.get(node.entity_id)!;
              const fill = TYPE_COLORS[node.entity_type] || "#334155";
              const isSelected = selectedNodeId === node.entity_id;
              const label =
                node.entity_id.length > 20 ? `${node.entity_id.slice(0, 18)}…` : node.entity_id;
              return (
                <g
                  key={node.entity_id}
                  data-testid="graph-node"
                  style={{ cursor: "pointer" }}
                  onClick={() => setSelectedNodeId(isSelected ? null : node.entity_id)}
                >
                  <circle
                    cx={p.x}
                    cy={p.y}
                    r={isSelected ? 15 : 11}
                    fill={fill}
                    stroke={isSelected ? "#f8fafc" : "#0b1120"}
                    strokeWidth={isSelected ? 2.5 : 1.5}
                  />
                  <text
                    x={p.x}
                    y={p.y + 24}
                    fill="#e2e8f0"
                    fontSize="11"
                    fontFamily="monospace"
                    textAnchor="middle"
                  >
                    {label}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>

        {selectedNode && (
          <div className="alert ok" style={{ marginTop: 12, marginBottom: 0 }}>
            <strong>{selectedNode.entity_id}</strong> ({selectedNode.entity_type}) · Aliases:{" "}
            <span className="mono">{selectedNode.aliases.join(", ") || "none"}</span>
          </div>
        )}
      </div>

      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h3>Compiled Documents ({overview?.corpus.document_list.length ?? 0})</h3>
          </div>
          <div className="table-wrap" style={{ maxHeight: 340, overflowY: "auto" }}>
            <table>
              <thead>
                <tr>
                  <th>Document</th>
                  <th>Status</th>
                  <th className="num">Chunks</th>
                  <th>ACL Scopes</th>
                </tr>
              </thead>
              <tbody>
                {(overview?.corpus.document_list ?? []).map((doc) => (
                  <tr key={doc.doc_id}>
                    <td>
                      <div className="mono">{doc.doc_id}@{doc.version}</div>
                      <div className="muted" style={{ fontSize: 11 }}>{doc.doc_family}</div>
                    </td>
                    <td>
                      <span
                        className={`badge ${
                          doc.lifecycle_status === "active"
                            ? "ok"
                            : doc.lifecycle_status === "conflicted"
                              ? "warn"
                              : "err"
                        }`}
                      >
                        {doc.lifecycle_status}
                      </span>
                    </td>
                    <td className="num">{doc.chunk_count}</td>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {doc.acl_scopes.join(", ")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h3>Entity Relations ({filteredEdges.length})</h3>
          </div>
          <div className="table-wrap" style={{ maxHeight: 340, overflowY: "auto" }}>
            <table>
              <thead>
                <tr>
                  <th>Source</th>
                  <th>Relation</th>
                  <th>Target</th>
                  <th>Source Doc</th>
                </tr>
              </thead>
              <tbody>
                {filteredEdges.map((edge, idx) => (
                  <tr key={`${edge.source_id}-${edge.relation}-${edge.target_id}-${idx}`}>
                    <td className="mono">{edge.source_id}</td>
                    <td>
                      <span
                        className="badge"
                        style={{
                          borderColor: RELATION_COLORS[edge.relation] || "var(--border)",
                          color: RELATION_COLORS[edge.relation] || "var(--text)",
                        }}
                      >
                        {edge.relation}
                      </span>
                    </td>
                    <td className="mono">{edge.target_id}</td>
                    <td className="mono muted" style={{ fontSize: 11 }}>{edge.doc_id}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}
