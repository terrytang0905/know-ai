import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { ENTITY_TYPE_ZH, RELATION_LABELS_ZH, formatLifecycleZh } from "../i18n.zh";
import type { AuthState, GraphEdge, GraphNode, HealthzResponse, OverviewResponse } from "../types";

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
  Team: "#6366f1",
  Entity: "#334155",
};

export function CompilerGraphExplorer({
  auth,
  health = null,
  refreshKey,
}: {
  auth: AuthState;
  health?: HealthzResponse | null;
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
    // 优先保证所有边端点节点被渲染，避免 SUPERSEDES / CONFLICTS_WITH 被截断
    const endpointFirst = [
      ...matching.filter((n) => edgeEndpoints.has(n.entity_id)),
      ...matching.filter((n) => !edgeEndpoints.has(n.entity_id)),
    ];
    return endpointFirst.slice(0, Math.max(48, edgeEndpoints.size));
  }, [overview, filteredEdges, filterText, relationFilter]);

  // 确定性双环径向布局，兼顾节点间距与清晰度
  const layout = useMemo(() => {
    const width = 980;
    const height = 470;
    const cx = width / 2;
    const cy = height / 2;
    const pos = new Map<string, { x: number; y: number }>();
    const count = Math.max(1, displayedNodes.length);
    displayedNodes.forEach((node, idx) => {
      const ring = count <= 10 ? 0.85 : idx % 2 === 0 ? 1 : 0.6;
      const angle = (idx / count) * Math.PI * 2 - Math.PI / 2;
      const rx = 385 * ring;
      const ry = 182 * ring;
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

  // 为高亮边计算带避让偏移的标签位置，消除与节点名称重叠
  const highlightedEdgeLabels = useMemo(() => {
    if (!selectedNodeId) return [];
    const nodeLabelBoxes = displayedNodes.map((n) => {
      const p = layout.pos.get(n.entity_id)!;
      const lbl = n.entity_id.length > 20 ? `${n.entity_id.slice(0, 18)}…` : n.entity_id;
      const halfW = Math.max(24, lbl.length * 3.5);
      return {
        x1: p.x - halfW - 4,
        y1: p.y - 16,
        x2: p.x + halfW + 4,
        y2: p.y + 32,
      };
    });

    const placedBoxes: Array<{ x1: number; y1: number; x2: number; y2: number }> = [];
    const overlaps = (
      a: { x1: number; y1: number; x2: number; y2: number },
      b: { x1: number; y1: number; x2: number; y2: number },
    ) => a.x1 < b.x2 && a.x2 > b.x1 && a.y1 < b.y2 && a.y2 > b.y1;

    return visibleSvgEdges
      .filter((e) => e.source_id === selectedNodeId || e.target_id === selectedNodeId)
      .map((edge, idx) => {
        const s = layout.pos.get(edge.source_id)!;
        const t = layout.pos.get(edge.target_id)!;
        const dx = t.x - s.x;
        const dy = t.y - s.y;
        const len = Math.hypot(dx, dy) || 1;
        const nx = -dy / len;
        const ny = dx / len;
        const textW = Math.max(66, edge.relation.length * 6.5 + 12);
        const textH = 18;

        // 尝试沿连线多组采样点 + 法向偏移寻找无重叠位置
        const candidates: Array<{ x: number; y: number }> = [];
        for (const frac of [0.5, 0.38, 0.62, 0.3, 0.7]) {
          const bx = s.x + dx * frac;
          const by = s.y + dy * frac;
          for (const offset of [18, -18, 32, -32, 46, -46]) {
            candidates.push({
              x: Math.min(layout.width - textW / 2 - 8, Math.max(textW / 2 + 8, bx + nx * offset)),
              y: Math.min(layout.height - textH / 2 - 6, Math.max(textH / 2 + 6, by + ny * offset)),
            });
          }
        }

        let chosen = candidates[0];
        for (const cand of candidates) {
          const box = {
            x1: cand.x - textW / 2 - 2,
            y1: cand.y - textH / 2 - 2,
            x2: cand.x + textW / 2 + 2,
            y2: cand.y + textH / 2 + 2,
          };
          const hitNode = nodeLabelBoxes.some((nb) => overlaps(box, nb));
          const hitLabel = placedBoxes.some((pb) => overlaps(box, pb));
          if (!hitNode && !hitLabel) {
            chosen = cand;
            placedBoxes.push(box);
            break;
          }
        }

        return {
          key: `lbl-${edge.source_id}-${edge.relation}-${edge.target_id}-${idx}`,
          edge,
          x: chosen.x,
          y: chosen.y,
          width: textW,
          height: textH,
          color: RELATION_COLORS[edge.relation] || "#94a3b8",
        };
      });
  }, [selectedNodeId, visibleSvgEdges, displayedNodes, layout]);

  const selectedNode = useMemo(
    () => (overview?.graph.nodes ?? []).find((n) => n.entity_id === selectedNodeId) || null,
    [overview, selectedNodeId],
  );

  const lifecycle = overview?.lifecycle_counts ?? {};
  const hydratedDocs = overview?.hydrated_docs ?? health?.engine_hydration?.hydrated_docs ?? 0;
  const hydratedChunks = overview?.hydrated_chunks ?? health?.engine_hydration?.hydrated_chunks ?? 0;
  const hydratedOntology = overview?.hydrated_ontology_terms ?? health?.engine_hydration?.hydrated_ontology_terms ?? 0;
  const hydratedKbs = overview?.hydrated_kbs ?? health?.engine_hydration?.hydrated_kbs ?? 0;
  const hydratedMemories = overview?.hydrated_memories ?? health?.engine_hydration?.hydrated_memories ?? 0;
  const hydratedSkills = overview?.hydrated_skills ?? health?.engine_hydration?.hydrated_skills ?? 0;
  const hasHydration =
    hydratedDocs + hydratedChunks + hydratedOntology + hydratedKbs + hydratedMemories + hydratedSkills > 0;

  return (
    <div data-testid="view-compiler">
      <div className="card">
        <div className="card-header">
          <h2>知识编译器与本体图谱浏览器</h2>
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
              {loading ? "刷新中..." : "刷新图谱概览"}
            </button>
          </div>
        </div>

        {error && <div className="alert err">{error}</div>}

        {hasHydration && (
          <div
            className="info-strip"
            style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}
            data-testid="hydration-badges"
            title="服务启动时从持久化存储（Milvus + Neo4j）自动冷回灌恢复的快照计数，反映启动时刻状态而非后续实时增删后的计数"
          >
            <strong>启动冷回灌快照（启动时刻恢复）：</strong>
            <span className="badge ok">文档: {hydratedDocs}</span>
            <span className="badge ok">分块: {hydratedChunks}</span>
            <span className="badge info">本体词条: {hydratedOntology}</span>
            <span className="badge info">自定义知识库: {hydratedKbs}</span>
            <span className="badge purple">分层记忆: {hydratedMemories}</span>
            <span className="badge purple">注册技能: {hydratedSkills}</span>
          </div>
        )}

        <div className="grid-4" style={{ marginBottom: 12 }}>
          <div className="kpi-card">
            <div className="kpi-label">已编译文档 / 分块数</div>
            <div className="kpi-value">
              {overview?.corpus.documents ?? 0} / {overview?.corpus.chunks ?? 0}
            </div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">生效 / 已废弃 / 冲突</div>
            <div className="kpi-value" style={{ fontSize: 18 }}>
              <span style={{ color: "var(--green)" }}>{lifecycle.active ?? 0}</span> /{" "}
              <span style={{ color: "var(--muted)" }}>{lifecycle.deprecated ?? 0}</span> /{" "}
              <span style={{ color: "var(--amber)" }}>{lifecycle.conflicted ?? 0}</span>
            </div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">本体图谱实体总数</div>
            <div className="kpi-value">{overview?.graph.stats.entities ?? 0}</div>
          </div>
          <div className="kpi-card">
            <div className="kpi-label">类型化关系边总数</div>
            <div className="kpi-value">{overview?.graph.stats.edges ?? 0}</div>
          </div>
        </div>

        <div className="btn-row">
          <input
            type="text"
            value={filterText}
            onChange={(e) => setFilterText(e.target.value)}
            placeholder="按实体名、别名、关系类型或来源文档 ID 筛选..."
            style={{ width: 310, maxWidth: "100%" }}
          />
          <select
            data-testid="select-relation-filter"
            value={relationFilter}
            onChange={(e) => setRelationFilter(e.target.value)}
          >
            <option value="ALL">全部关系类型 (ALL)</option>
            {Object.entries(RELATION_LABELS_ZH).map(([rel, info]) => (
              <option key={rel} value={rel}>
                {info.label}
              </option>
            ))}
          </select>
          <span className="muted" data-testid="graph-canvas-counts">
            已绘节点 {displayedNodes.length} 个 · 已绘边 {visibleSvgEdges.length} / {filteredEdges.length} 条（图谱总边数{" "}
            {overview?.graph.stats.edges ?? 0}）
          </span>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h3>交互式本体图谱（点击任意节点高亮关联边并查看别名）</h3>
          <div className="latency-legend">
            {Object.entries(RELATION_COLORS).map(([rel, color]) => (
              <span key={rel} title={RELATION_LABELS_ZH[rel]?.desc || rel}>
                <span className="legend-dot" style={{ background: color }} />
                {RELATION_LABELS_ZH[rel]?.label || rel}
              </span>
            ))}
          </div>
        </div>

        <div className="graph-svg-wrap">
          {displayedNodes.length === 0 ? (
            <div className="muted" style={{ padding: 36, textAlign: "center" }} data-testid="graph-empty-state">
              当前筛选条件下暂无可绘制的本体节点或关系边，请尝试清空关键词或切换为「全部关系类型」。
            </div>
          ) : (
            <svg
              data-testid="ontology-graph-svg"
              viewBox={`0 0 ${layout.width} ${layout.height}`}
              width="100%"
              height="470"
              role="img"
              aria-label="Know AI 本体关系图谱"
            >
              <defs>
                <marker
                  id="arrow"
                  viewBox="0 0 10 10"
                  refX="22"
                  refY="5"
                  markerWidth="6"
                  markerHeight="6"
                  orient="auto-start-reverse"
                >
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="#64748b" />
                </marker>
              </defs>

              {/* 关系边层 */}
              {visibleSvgEdges.map((edge, idx) => {
                const s = layout.pos.get(edge.source_id)!;
                const t = layout.pos.get(edge.target_id)!;
                const color = RELATION_COLORS[edge.relation] || "#64748b";
                const isHighlighted =
                  selectedNodeId === edge.source_id || selectedNodeId === edge.target_id;
                return (
                  <g
                    key={`${edge.source_id}-${edge.relation}-${edge.target_id}-${idx}`}
                    data-relation={edge.relation}
                  >
                    <line
                      x1={s.x}
                      y1={s.y}
                      x2={t.x}
                      y2={t.y}
                      stroke={color}
                      strokeWidth={isHighlighted ? 2.5 : 1.5}
                      strokeOpacity={selectedNodeId && !isHighlighted ? 0.18 : 0.82}
                      markerEnd="url(#arrow)"
                    />
                  </g>
                );
              })}

              {/* 实体节点层 */}
              {displayedNodes.map((node) => {
                const p = layout.pos.get(node.entity_id)!;
                const fill = TYPE_COLORS[node.entity_type] || "#334155";
                const isSelected = selectedNodeId === node.entity_id;
                const label =
                  node.entity_id.length > 20 ? `${node.entity_id.slice(0, 18)}…` : node.entity_id;
                const zhType = ENTITY_TYPE_ZH[node.entity_type] || node.entity_type;
                return (
                  <g
                    key={node.entity_id}
                    data-testid="graph-node"
                    data-entity-id={node.entity_id}
                    style={{ cursor: "pointer" }}
                    onClick={() => setSelectedNodeId(isSelected ? null : node.entity_id)}
                  >
                    <title>
                      {node.entity_id}（{zhType}）{node.aliases.length > 0 ? ` · 别名：${node.aliases.join(" / ")}` : ""}
                    </title>
                    <circle
                      cx={p.x}
                      cy={p.y}
                      r={isSelected ? 14 : 10.5}
                      fill={fill}
                      stroke={isSelected ? "#f8fafc" : "#0b1120"}
                      strokeWidth={isSelected ? 2.5 : 1.5}
                    />
                    <text
                      x={p.x}
                      y={p.y + 23}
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

              {/* 高亮边标签顶层（带半透明暗色底板与避让偏移） */}
              {highlightedEdgeLabels.map((item) => (
                <g key={item.key} data-testid="highlighted-edge-label" style={{ pointerEvents: "none" }}>
                  <rect
                    x={item.x - item.width / 2}
                    y={item.y - item.height / 2}
                    width={item.width}
                    height={item.height}
                    rx={4}
                    fill="rgba(11, 17, 32, 0.92)"
                    stroke={item.color}
                    strokeWidth={1}
                  />
                  <text
                    x={item.x}
                    y={item.y + 3.5}
                    fill={item.color}
                    fontSize="10"
                    fontFamily="monospace"
                    textAnchor="middle"
                  >
                    {item.edge.relation}
                  </text>
                </g>
              ))}
            </svg>
          )}
        </div>

        {selectedNode && (
          <div className="alert ok" style={{ marginTop: 12, marginBottom: 0 }}>
            <strong>{selectedNode.entity_id}</strong>（{ENTITY_TYPE_ZH[selectedNode.entity_type] || selectedNode.entity_type}）· 别名：{" "}
            <span className="mono">{selectedNode.aliases.join("、") || "无"}</span>
          </div>
        )}
      </div>

      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h3>已编译文档列表（共 {overview?.corpus.document_list.length ?? 0} 篇）</h3>
            <span className="table-scroll-hint" style={{ marginBottom: 0 }}>
              支持左右滑动 ↔
            </span>
          </div>
          <div className="table-wrap" style={{ maxHeight: 340, overflowY: "auto" }}>
            <table>
              <thead>
                <tr>
                  <th>文档与版本</th>
                  <th>生命周期</th>
                  <th className="num">分块数</th>
                  <th>ACL 权限</th>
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
                        {formatLifecycleZh(doc.lifecycle_status)}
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
            <h3>实体关系明细（共 {filteredEdges.length} 条）</h3>
            <span className="table-scroll-hint" style={{ marginBottom: 0 }}>
              完整列自动折行 / 支持滑动 ↔
            </span>
          </div>
          <div className="table-wrap" style={{ maxHeight: 340, overflowY: "auto" }}>
            <table className="entity-relations-table">
              <thead>
                <tr>
                  <th>源实体</th>
                  <th>关系类型</th>
                  <th>目标实体</th>
                  <th>来源文档</th>
                </tr>
              </thead>
              <tbody>
                {filteredEdges.map((edge, idx) => (
                  <tr key={`${edge.source_id}-${edge.relation}-${edge.target_id}-${idx}`}>
                    <td className="mono">{edge.source_id}</td>
                    <td>
                      <span
                        className="badge"
                        title={RELATION_LABELS_ZH[edge.relation]?.desc || edge.relation}
                        style={{
                          borderColor: RELATION_COLORS[edge.relation] || "var(--border)",
                          color: RELATION_COLORS[edge.relation] || "var(--text)",
                        }}
                      >
                        {edge.relation}
                      </span>
                    </td>
                    <td className="mono">{edge.target_id}</td>
                    <td className="mono muted" style={{ fontSize: 11 }} title={edge.doc_id}>
                      {edge.doc_id}
                    </td>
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
