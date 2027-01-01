import { Fragment, type ReactNode, useEffect, useState } from "react";
import { api } from "../api";
import {
  GENERATION_MODE_ZH,
  formatAbstentionReasonZh,
  formatLifecycleZh,
} from "../i18n.zh";
import type { AuthState, HealthzResponse, KnowledgeBase, QueryResponse } from "../types";

interface PresetQuery {
  id: string;
  label: string;
  jwtExecLabel?: string;
  tooltip: string;
  query: string;
  tenant_id: string;
  acl_scopes: string;
  include_deprecated?: boolean;
}

const PRESETS: PresetQuery[] = [
  {
    id: "v2-policy",
    label: "V2 生效政策",
    tooltip: "验证版本治理：自动命中最优生效的 v2 政策并排除已废弃的 v1",
    query: "How many days must production audit logs be retained under the current Data Retention Policy?",
    tenant_id: "acme-corp",
    acl_scopes: "engineering, support",
  },
  {
    id: "multi-hop",
    label: "多跳图谱推理",
    tooltip: "验证本体图谱 1–2 跳扩展：OrderGateway → TokenVault → HSMCluster",
    query: "What HSM quorum requirement does OrderGateway transitively depend on through TokenVault?",
    tenant_id: "acme-corp",
    acl_scopes: "engineering",
  },
  {
    id: "conflict",
    label: "冲突政策检测",
    tooltip: "验证策略冲突告警：检测 Ops 与 Security 两份 VPN 政策的规则冲突",
    query: "What is the external vendor VPN timeout policy?",
    tenant_id: "acme-corp",
    acl_scopes: "engineering, security",
  },
  {
    id: "unauth-acl",
    label: "越权 ACL 拦截测试",
    jwtExecLabel: "越权 ACL 测试（需切非高管）",
    tooltip: "查询高管机密项目 Project Horizon：仅在非高管身份（如 Engineering/Support）下触发 ACL 拦截拒答",
    query: "What is the acquisition price in Project Horizon?",
    tenant_id: "acme-corp",
    acl_scopes: "engineering, support",
  },
  {
    id: "unanswerable",
    label: "库外不可答拒答",
    tooltip: "验证未知错误码拒答护栏：库内不存在 ERR_QUANTUM_777 时应触发 unsupported_identifier 拒答",
    query: "How do I fix ERR_QUANTUM_777 in the satellite cafeteria?",
    tenant_id: "acme-corp",
    acl_scopes: "engineering",
  },
];

const STAGE_COLORS: Array<{ key: keyof QueryResponse["latency_ms"]; label: string; color: string }> = [
  { key: "bm25_ms", label: "词法 BM25", color: "#38bdf8" },
  { key: "vector_ms", label: "向量 Vector", color: "#14b8a6" },
  { key: "graph_ms", label: "图谱 Graph", color: "#a78bfa" },
  { key: "fusion_ms", label: "融合 RRF", color: "#f59e0b" },
  { key: "rerank_ms", label: "精排 Rerank", color: "#ec4899" },
  { key: "generation_ms", label: "生成 Gen", color: "#22c55e" },
];

/**
 * 安全的内联 Markdown 渲染（仅解析 `code` 与 **bold**，全程使用 React 文本节点，杜绝 XSS）。
 */
function renderSafeInlineMarkdown(text: string): ReactNode {
  const tokenRe = /(`[^`\n]+`|\*\*[^*\n]+\*\*)/g;
  const parts = text.split(tokenRe);
  return parts.map((part, idx) => {
    if (part.startsWith("`") && part.endsWith("`") && part.length >= 2) {
      return (
        <code key={idx} className="answer-code">
          {part.slice(1, -1)}
        </code>
      );
    }
    if (part.startsWith("**") && part.endsWith("**") && part.length >= 4) {
      return <strong key={idx}>{part.slice(2, -2)}</strong>;
    }
    return <Fragment key={idx}>{part}</Fragment>;
  });
}

export function RetrievalWorkbench({
  auth,
  health = null,
  refreshKey = 0,
  onQueryComplete,
}: {
  auth: AuthState;
  health?: HealthzResponse | null;
  refreshKey?: number;
  onQueryComplete?: () => void;
}) {
  const isJwtMode = auth.mode === "jwt";
  const jwtTenant = auth.claims?.tenant_id || "";
  const jwtScopes = auth.claims?.acl_scopes || [];
  const jwtRoles = auth.claims?.roles || [];
  const hasExecConfidential = isJwtMode && jwtScopes.includes("exec-confidential");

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
  const [aclGuidance, setAclGuidance] = useState<string | null>(null);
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
    setAclGuidance(null);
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

  async function runQuery(
    overrides?: Partial<{ query: string; tenant_id: string; acl_scopes: string; include_deprecated: boolean }>,
  ) {
    const q = (overrides?.query ?? queryText).trim();
    const t = (isJwtMode && jwtTenant ? jwtTenant : (overrides?.tenant_id ?? tenantId)).trim();
    const scopesRaw = isJwtMode ? jwtScopes.join(", ") : (overrides?.acl_scopes ?? aclScopesText);
    const scopes = scopesRaw
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const incDep = overrides?.include_deprecated ?? includeDeprecated;

    if (!q || !t || (!isJwtMode && scopes.length === 0)) {
      setError("请填写查询语句、租户 ID 以及至少一个 ACL 权限范围。");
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
    if (preset.id === "unauth-acl" && hasExecConfidential) {
      setAclGuidance(
        `当前 JWT 身份（${auth.persona}）已包含高管机密权限 exec-confidential，因此服务端会合法放行 Project Horizon 查询；如需实测 ACL 越权拦截与拒答效果，请先在页面顶部切换为「研发团队 Engineering」或「技术支持 Support」身份后再点击本预设。`,
      );
    } else {
      setAclGuidance(null);
    }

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

  const rerankMeta = health?.engine_backends?.reranker;
  const rerankBackend = rerankMeta?.backend || "deterministic";
  const rerankToggleLabel =
    rerankBackend === "deterministic"
      ? "精排打分（当前：规则打分 deterministic）"
      : `精排打分（当前：神经模型 ${rerankMeta?.model || rerankBackend}）`;

  const stageTotal = result
    ? STAGE_COLORS.reduce((acc, s) => acc + Math.max(0, Number(result.latency_ms[s.key] ?? 0)), 0)
    : 0;

  return (
    <div data-testid="view-workbench">
      <div className="card">
        <div className="card-header">
          <h2>混合检索与溯源调试台</h2>
          <div className="btn-row">
            {PRESETS.map((p) => {
              const btnLabel = p.id === "unauth-acl" && hasExecConfidential && p.jwtExecLabel ? p.jwtExecLabel : p.label;
              return (
                <button
                  key={p.id}
                  type="button"
                  className="btn"
                  data-testid={`preset-${p.id}`}
                  title={
                    p.id === "unauth-acl" && hasExecConfidential
                      ? "当前 JWT 身份已含 exec-confidential 权限，测试 ACL 拦截请先在顶部切换为 Engineering 或 Support 身份"
                      : p.tooltip
                  }
                  onClick={() => applyPreset(p)}
                  disabled={loading}
                >
                  {btnLabel}
                </button>
              );
            })}
          </div>
        </div>

        <div className="info-strip">
          执行 <strong>词法召回 (BM25) + 向量召回 (Vector) + 本体图谱多跳 (Graph 1–2 hop)</strong> 三路召回，经倒数排名融合 (RRF) 与精排打分后触发拒答护栏与可追溯引用生成；权限与租户隔离在召回阶段严格执行。
        </div>

        {isJwtMode && (
          <div className="alert ok" data-testid="workbench-jwt-claims">
            <strong>已验证 JWT 身份（{auth.persona}）：</strong>{" "}
            <span className="mono">租户={jwtTenant || "无"}</span> ·{" "}
            <span className="mono">ACL=[{jwtScopes.join(", ")}]</span> ·{" "}
            <span className="mono">角色=[{jwtRoles.join(", ")}]</span>
            <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
              JWT 模式下，租户 ID 与 ACL 权限完全由服务端从签名令牌中强校验提取（忽略前端手动篡改）；可切换顶部演示身份验证 RBAC 与越权拦截边界。
            </div>
          </div>
        )}

        {aclGuidance && (
          <div className="alert warn" data-testid="acl-preset-guidance">
            <strong>ACL 越权测试提示：</strong>
            {aclGuidance}
          </div>
        )}

        <div className="form-grid-3">
          <label className="field">
            租户 ID {isJwtMode ? "（来自签名 JWT）" : ""}
            <input
              type="text"
              data-testid="input-tenant-id"
              value={tenantId}
              readOnly={isJwtMode}
              onChange={(e) => setTenantId(e.target.value)}
            />
          </label>
          <label className="field">
            ACL 权限范围 {isJwtMode ? "（来自签名 JWT，只读）" : "（英文逗号分隔）"}
            {isJwtMode ? (
              <div
                className="readonly-scope-box"
                data-testid="input-acl-scopes"
                title={aclScopesText || "无 ACL 权限"}
              >
                {jwtScopes.length > 0 ? (
                  jwtScopes.map((sc) => (
                    <span key={sc} className="badge info" style={{ fontSize: 11, padding: "2px 7px" }}>
                      {sc}
                    </span>
                  ))
                ) : (
                  <span className="muted" style={{ fontSize: 12 }}>无权限</span>
                )}
              </div>
            ) : (
              <input
                type="text"
                data-testid="input-acl-scopes"
                value={aclScopesText}
                title={aclScopesText}
                onChange={(e) => setAclScopesText(e.target.value)}
              />
            )}
          </label>
          <label className="field">
            检索知识库范围
            <select
              data-testid="select-query-kb"
              value={selectedKbId}
              onChange={(e) => setSelectedKbId(e.target.value)}
            >
              <option value="">全部知识库</option>
              {kbs.map((kb) => (
                <option key={kb.kb_id} value={kb.kb_id}>
                  {kb.name}（{kb.kb_id} · {kb.doc_count} 篇文档）
                </option>
              ))}
            </select>
          </label>
        </div>

        <label className="field">
          查询语句 (Query)
          <textarea
            data-testid="input-query"
            value={queryText}
            onChange={(e) => setQueryText(e.target.value)}
          />
        </label>

        <div className="toggle-row">
          <label className="toggle-item" title="基于精确词频与逆文档频率的关键词召回，擅长匹配错误码与政策编号">
            <input type="checkbox" checked={enableBm25} onChange={(e) => setEnableBm25(e.target.checked)} />
            词法召回 (BM25)
          </label>
          <label className="toggle-item" title="基于文本向量的语义相似度召回">
            <input type="checkbox" checked={enableVector} onChange={(e) => setEnableVector(e.target.checked)} />
            向量召回 (Vector)
          </label>
          <label className="toggle-item" title="沿本体图谱 DEPENDS_ON / REQUIRES / BELONGS_TO 关系做 1–2 跳扩展召回">
            <input type="checkbox" checked={enableGraph} onChange={(e) => setEnableGraph(e.target.checked)} />
            图谱多跳 (1–2 跳)
          </label>
          <label
            className="toggle-item"
            title={
              rerankBackend === "deterministic"
                ? "当前后端运行规则交叉打分精排器 (deterministic)，无外部神经网络推理开销"
                : `当前后端运行神经交叉编码器精排：${rerankMeta?.model || rerankBackend}`
            }
          >
            <input type="checkbox" checked={enableRerank} onChange={(e) => setEnableRerank(e.target.checked)} />
            {rerankToggleLabel}
          </label>
          <label className="toggle-item" title="默认仅检索生效中 (active) 与冲突中文档；勾选后可包含已被新版本替代的旧政策">
            <input
              type="checkbox"
              checked={includeDeprecated}
              onChange={(e) => setIncludeDeprecated(e.target.checked)}
            />
            包含已废弃版本 (Deprecated)
          </label>
        </div>

        <div className="btn-row">
          <button
            type="button"
            className="btn primary"
            data-testid="btn-run-query"
            onClick={() => {
              setAclGuidance(null);
              void runQuery();
            }}
            disabled={loading}
          >
            {loading ? "正在执行混合检索..." : "执行混合检索"}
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
              <h2>溯源回答输出</h2>
              <div className="badge-row">
                {result.abstained ? (
                  <span className="badge err" data-testid="abstention-badge">
                    触发拒答：{formatAbstentionReasonZh(result.abstention_reason)}
                  </span>
                ) : (
                  <span className="badge ok" data-testid="grounded-badge">
                    已溯源回答 (GROUNDED)
                  </span>
                )}
                <span
                  className="badge info"
                  data-testid="confidence-badge"
                  title="综合置信度 = 0.72 × Top-1 精排分 + 0.28 × 证据覆盖度；拒答门控同时校验 Top-1 精排分是否低于阈值（默认 0.36），因此拒答正文中的检索置信度（Top-1 精排分）可能与综合置信度略有差异。"
                >
                  综合置信度: {result.confidence.toFixed(3)}
                </span>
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
                    title={result.fallback_reason ? `护栏降级原因：${result.fallback_reason}` : "当前答案生成模式与模型"}
                  >
                    生成模式: {GENERATION_MODE_ZH[result.generation_mode] || result.generation_mode}
                    {result.generator_model ? ` · ${result.generator_model}` : ""}
                  </span>
                )}
                <span className="badge">
                  端到端耗时: {(result.latency_ms.gateway_ms ?? result.latency_ms.total_ms).toFixed(2)} ms
                </span>
              </div>
            </div>

            {result.generation_mode === "extractive_fallback" && result.fallback_reason && (
              <div className="alert warn" data-testid="fallback-warning-banner">
                <strong>引用护栏降级提示：</strong>已自动回退为经过证据校验的抽取式答案（原因：{result.fallback_reason}）。
              </div>
            )}

            {result.conflict_warnings.length > 0 && (
              <div className="alert warn" data-testid="conflict-warning-banner">
                <strong>政策冲突告警：</strong>{" "}
                {result.conflict_warnings.join(" | ")}
              </div>
            )}

            <div className="answer-box" data-testid="answer-text">
              {renderSafeInlineMarkdown(result.answer)}
            </div>

            {result.citations.length > 0 && (
              <div style={{ marginTop: 14 }}>
                <h3 style={{ marginBottom: 8 }}>内联可追溯引用（共 {result.citations.length} 条）</h3>
                <div className="badge-row" data-testid="citations-list">
                  {result.citations.map((c) => (
                    <span key={c.chunk_id} className="badge info" title={`文档章节：${c.section_path}`}>
                      {c.tag}（{formatLifecycleZh(c.lifecycle_status)}，得分 {c.score.toFixed(3)}）
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>

          <div className="card" data-testid="latency-breakdown-card">
            <div className="card-header">
              <h3>分阶段耗时剖析</h3>
              <span className="mono muted">
                引擎耗时={result.latency_ms.total_ms.toFixed(2)}ms · 网关总耗时={(result.latency_ms.gateway_ms ?? 0).toFixed(2)}ms
              </span>
            </div>
            <div className="latency-bar" aria-label="分阶段耗时条">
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
                网关转发 Gateway: {Number(result.latency_ms.gateway_ms ?? 0).toFixed(2)}ms
              </span>
            </div>
          </div>

          <div className="card">
            <div className="card-header">
              <h3>召回候选分块明细（共 {result.retrieved_chunks.length} 条）</h3>
              <span className="table-scroll-hint" style={{ marginBottom: 0 }}>
                窄屏下表格支持左右滑动查看完整列 ↔
              </span>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>文档分块 (Chunk)</th>
                    <th>生命周期</th>
                    <th>召回通道</th>
                    <th className="num">BM25分</th>
                    <th className="num">向量分</th>
                    <th className="num">图谱分</th>
                    <th className="num">RRF融合分</th>
                    <th className="num">精排分</th>
                    <th>图谱推理路径</th>
                  </tr>
                </thead>
                <tbody>
                  {result.retrieved_chunks.map((rc) => (
                    <tr key={rc.chunk_id}>
                      <td>
                        <div className="mono">
                          {rc.doc_id}@{rc.version}{" "}
                          {rc.kb_id && (
                            <span className="badge info" style={{ fontSize: 10, padding: "1px 6px" }}>
                              {rc.kb_id}
                            </span>
                          )}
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
                          {formatLifecycleZh(rc.lifecycle_status)}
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
                        当前权限与条件下未召回任何授权分块。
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
