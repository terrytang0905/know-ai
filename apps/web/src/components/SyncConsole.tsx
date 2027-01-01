import { useEffect, useState } from "react";
import { api } from "../api";
import { buildBackendBadges } from "../i18n.zh";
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
  const backendBadges = buildBackendBadges(health, metrics, auth.mode, false);
  const sampleDocCount = samples?.documents.length ?? 0;

  return (
    <div data-testid="view-sync">
      <div className="card">
        <div className="card-header">
          <h2>实时网关指标与运行后端栈</h2>
          <button type="button" className="btn" onClick={() => void refresh()} disabled={busy}>
            刷新指标
          </button>
        </div>

        <div className="badge-row" style={{ marginBottom: 14 }} data-testid="sync-backend-badges">
          {backendBadges.map((b) => (
            <span key={b.key} className={`badge ${b.tone}`} data-testid={b.testId} title={b.tooltip}>
              {b.label}: {b.value}
            </span>
          ))}
        </div>

        <div className="grid-4" data-testid="sync-metrics-grid">
          <div className="kpi-card" title="网关累计处理的混合检索查询请求总数">
            <div className="kpi-label">总查询数 (Total Queries)</div>
            <div className="kpi-value">{metrics?.total_queries ?? 0}</div>
          </div>
          <div className="kpi-card" title="因权限不足、置信度过低或库外标识触发安全拒答的次数">
            <div className="kpi-label">触发拒答数 (Abstained)</div>
            <div className="kpi-value">{metrics?.abstained_queries ?? 0}</div>
          </div>
          <div className="kpi-card" title="查询端到端响应耗时的 50 分位与 95 分位">
            <div className="kpi-label">查询耗时 P50 / P95</div>
            <div className="kpi-value" style={{ fontSize: 17 }}>
              {(metrics?.p50_latency_ms ?? 0).toFixed(1)} / {(metrics?.p95_latency_ms ?? 0).toFixed(1)} ms
            </div>
          </div>
          <div className="kpi-card" title="同步消费失败后进入死信队列 (DLQ) 的异常消息数，正常应为 0">
            <div className="kpi-label">死信队列 (DLQ)</div>
            <div
              className="kpi-value"
              style={{ color: (metrics?.dlq_size ?? 0) === 0 ? "var(--green)" : "var(--red)" }}
            >
              {metrics?.dlq_size ?? 0}
            </div>
          </div>
          <div className="kpi-card" title="已写入消息总线（Kafka / 内存队列）的增量同步事件数">
            <div className="kpi-label">已发布同步事件</div>
            <div className="kpi-value">{metrics?.sync_events_published ?? 0}</div>
          </div>
          <div className="kpi-card" title="已被消费者成功投递并写入知识引擎索引的事件数">
            <div className="kpi-label">已应用同步事件</div>
            <div className="kpi-value">{metrics?.sync_events_applied ?? 0}</div>
          </div>
          <div className="kpi-card" title="基于文档内容哈希 (content_hash) 判定无变更而幂等跳过的重复写入数">
            <div className="kpi-label">幂等去重跳过 (Dedup)</div>
            <div className="kpi-value">{metrics?.sync_dedup_skipped ?? 0}</div>
          </div>
          <div className="kpi-card" title="异步同步消费者当前已提交的消息位点偏移量">
            <div className="kpi-label">消费位点 (Offset)</div>
            <div className="kpi-value">{metrics?.consumer_offset ?? 0}</div>
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h2>增量同步与幂等对账操作</h2>
          <span className="muted">
            已加载样本语料：{" "}
            {samples
              ? `${sampleDocCount} 篇文档，${samples.ontology_terms?.length ?? 0} 条本体词表（租户 ${tenantId}）`
              : !canAdmin
                ? "需要 admin 角色方可读取样本语料"
                : !samplesEnabled
                  ? "服务端已禁用开发样本接口"
                  : "正在加载样本..."}
          </span>
        </div>

        <div className="info-strip" data-testid="sync-reconcile-scope-note">
          <strong>双次全量对账幂等与安全作用域说明：</strong>
          所有写入与删除均经由事件总线 (EventBus) 异步消费并按内容哈希幂等去重。点击「执行双次全量对账」仅在{" "}
          <span className="mono">kb_id = default</span> 且限定样本来源集合（<span className="mono">source_systems</span>）的作用域内连续执行两轮快照比对：第一轮补齐缺失样本文档与本体词表，第二轮应满足{" "}
          <span className="mono">events_emitted = 0</span> 且 <span className="mono">writes_applied = 0</span>；<strong>不会误删自定义知识库或手动上传的非样本文档</strong>。
        </div>

        {isJwtMode && !canWrite && (
          <div className="alert warn" data-testid="sync-rbac-notice">
            当前演示身份 <strong>{auth.persona}</strong> 仅具备角色 [{roles.join(", ") || "无"}]。请在页面顶部切换为{" "}
            <strong>管理员 Admin</strong> 身份后再执行增量导入、双次对账、本体注册或删除文档操作。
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
              void runAction("导入前 10 篇样本（含本体词表）", async () => {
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
            导入前 10 篇样本
          </button>

          <button
            type="button"
            className="btn"
            data-testid="btn-repeat-ingest"
            disabled={busy || !samples}
            onClick={() =>
              void runAction("重复导入幂等去重验证（前 10 篇）", () => api.ingestBatch(samples!.documents.slice(0, 10)))
            }
          >
            重复导入（去重验证）
          </button>

          <button
            type="button"
            className="btn primary"
            data-testid="btn-double-reconcile"
            disabled={busy || !samples}
            onClick={() =>
              void runAction(`双次全量对账（${samples!.documents.length} 篇样本 + 本体词表）`, async () => {
                const terms = samples!.ontology_terms ?? [];
                const ontology = terms.length > 0 ? await api.registerOntology(tenantId, terms) : null;
                const sampleSources = Array.from(
                  new Set(samples!.documents.map((d) => (d.source || "").trim()).filter(Boolean)),
                );
                const scopeOpts = {
                  kb_id: "default",
                  source_systems: sampleSources,
                  allow_orphan_delete: true,
                };
                const pass1 = await api.reconcile(tenantId, samples!.documents, scopeOpts);
                const pass2 = await api.reconcile(tenantId, samples!.documents, scopeOpts);
                return {
                  ontology_terms_registered: Number(ontology?.count ?? 0),
                  ontology,
                  scope: scopeOpts,
                  pass1,
                  pass2,
                };
              })
            }
          >
            执行双次全量对账{samples ? `（${sampleDocCount} 篇）` : ""}
          </button>
        </div>

        <div className="btn-row">
          <input
            type="text"
            value={deleteDocId}
            onChange={(e) => setDeleteDocId(e.target.value)}
            placeholder="输入待写入或删除的 doc_id"
            style={{ width: 220, maxWidth: "100%" }}
          />
          <button
            type="button"
            className="btn"
            disabled={busy || !deleteDocId.trim()}
            onClick={() =>
              void runAction(`写入临时测试文档（${deleteDocId}）`, () =>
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
            写入临时文档
          </button>
          <button
            type="button"
            className="btn danger"
            data-testid="btn-delete-doc"
            disabled={busy || !deleteDocId.trim()}
            onClick={() =>
              void runAction(`删除文档并传播清理（${deleteDocId}）`, () => api.deleteDoc(tenantId, deleteDocId.trim()))
            }
          >
            删除文档
          </button>
        </div>
      </div>

      <div className="card" data-testid="sync-log-card">
        <div className="card-header">
          <h3>同步操作实时响应日志</h3>
        </div>
        {logs.length === 0 ? (
          <div className="muted">点击上方导入、重复去重、双次对账或删除按钮后，可在此查看网关返回的完整 JSON 响应。</div>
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
