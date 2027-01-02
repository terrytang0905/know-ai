import { useEffect, useState } from "react";
import { api } from "../api";
import {
  CONNECTOR_MODE_ZH,
  CONNECTOR_SECURITY_NOTE_ZH,
  CONNECTOR_STATUS_ZH,
  CONNECTOR_TYPE_ZH,
  buildBackendBadges,
} from "../i18n.zh";
import type {
  AuthState,
  ConnectorSettings,
  ConnectorType,
  ConnectorView,
  CorpusSamplesResponse,
  HealthzResponse,
  MetricsSnapshot,
} from "../types";

interface LogEntry {
  ts: string;
  action: string;
  result: unknown;
}

interface ConnectorFormState {
  connectorId: string;
  name: string;
  type: ConnectorType;
  kbId: string;
  aclScopes: string;
  enabled: boolean;
  pollIntervalSeconds: string;
  // Git
  repoPath: string;
  repoUrl: string;
  branch: string;
  pathPrefix: string;
  includeGlobs: string;
  excludeGlobs: string;
  // Confluence
  baseUrl: string;
  spaceKey: string;
  apiMode: "v2" | "v1";
  authMode: "bearer" | "basic";
  email: string;
  cqlFilter: string;
  // Feishu
  appIdEnv: string;
  appSecretEnv: string;
  spaceId: string;
  folderToken: string;
  documentIds: string;
  // Shared credential env names (NEVER plaintext secrets)
  tokenEnv: string;
  webhookSecretEnv: string;
}

const DEFAULT_CONNECTOR_FORM: ConnectorFormState = {
  connectorId: "",
  name: "",
  type: "git",
  kbId: "default",
  aclScopes: "engineering, public",
  enabled: true,
  pollIntervalSeconds: "0",
  repoPath: "",
  repoUrl: "",
  branch: "main",
  pathPrefix: "",
  includeGlobs: "*.md, *.markdown, *.txt",
  excludeGlobs: ".git/**, node_modules/**, vendor/**",
  baseUrl: "",
  spaceKey: "",
  apiMode: "v2",
  authMode: "bearer",
  email: "",
  cqlFilter: "",
  appIdEnv: "FEISHU_APP_ID",
  appSecretEnv: "FEISHU_APP_SECRET",
  spaceId: "",
  folderToken: "",
  documentIds: "",
  tokenEnv: "",
  webhookSecretEnv: "",
};

function splitCSV(raw: string): string[] {
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

function formatCursorShort(cursor?: string): string {
  if (!cursor) return "（尚未同步）";
  if (cursor.length > 24) {
    return `${cursor.slice(0, 12)}…`;
  }
  return cursor;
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
  const [connectors, setConnectors] = useState<ConnectorView[]>([]);
  const [deleteDocId, setDeleteDocId] = useState("temp-console-doc");
  const [purgeOnDelete, setPurgeOnDelete] = useState(true);
  const [form, setForm] = useState<ConnectorFormState>(DEFAULT_CONNECTOR_FORM);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [logs, setLogs] = useState<LogEntry[]>([]);

  const isJwtMode = auth.mode === "jwt";
  const roles = auth.claims?.roles ?? [];
  const canAdmin = !isJwtMode || roles.includes("admin");
  const canWrite = !isJwtMode || roles.includes("admin") || roles.includes("sync");
  const samplesEnabled = health?.dev_samples_enabled !== false;

  const tenantId = auth.claims?.tenant_id || samples?.tenant_id || "acme-corp";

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

    if (canWrite) {
      try {
        const res = await api.listConnectors(tenantId);
        setConnectors(res.connectors ?? []);
      } catch (err) {
        setConnectors([]);
        setError(err instanceof Error ? err.message : String(err));
      }
    } else {
      setConnectors([]);
    }
  }

  useEffect(() => {
    void refresh();
  }, [auth.token, auth.mode, auth.claims?.tenant_id, canAdmin, canWrite, samplesEnabled]);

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

  function handleTypeSwitch(nextType: ConnectorType) {
    setForm((prev) => ({
      ...prev,
      type: nextType,
      baseUrl:
        nextType === "feishu" && !prev.baseUrl
          ? "https://open.feishu.cn"
          : nextType === "confluence" && prev.baseUrl === "https://open.feishu.cn"
            ? ""
            : prev.baseUrl,
      tokenEnv:
        nextType === "confluence" && !prev.tokenEnv
          ? "CONFLUENCE_API_TOKEN"
          : nextType === "git" && prev.tokenEnv === "CONFLUENCE_API_TOKEN"
            ? ""
            : prev.tokenEnv,
    }));
  }

  function startEditConnector(view: ConnectorView) {
    const cfg = view.config;
    const s = cfg.settings || {};
    setEditingId(cfg.connector_id);
    setForm({
      connectorId: cfg.connector_id,
      name: cfg.name,
      type: cfg.type,
      kbId: cfg.kb_id || "default",
      aclScopes: (cfg.acl_scopes || []).join(", "),
      enabled: cfg.enabled,
      pollIntervalSeconds: String(cfg.poll_interval_seconds ?? 0),
      repoPath: s.repo_path || "",
      repoUrl: s.repo_url || "",
      branch: s.branch || "",
      pathPrefix: s.path_prefix || "",
      includeGlobs: (s.include_globs || ["*.md", "*.markdown", "*.txt"]).join(", "),
      excludeGlobs: (s.exclude_globs || [".git/**", "node_modules/**", "vendor/**"]).join(", "),
      baseUrl: s.base_url || (cfg.type === "feishu" ? "https://open.feishu.cn" : ""),
      spaceKey: s.space_key || "",
      apiMode: s.api_mode === "v1" ? "v1" : "v2",
      authMode: s.auth_mode === "basic" ? "basic" : "bearer",
      email: s.email || "",
      cqlFilter: s.cql_filter || "",
      appIdEnv: s.app_id_env || "FEISHU_APP_ID",
      appSecretEnv: s.app_secret_env || "FEISHU_APP_SECRET",
      spaceId: s.space_id || "",
      folderToken: s.folder_token || "",
      documentIds: (s.document_ids || []).join(", "),
      tokenEnv: s.token_env || "",
      webhookSecretEnv: s.webhook_secret_env || "",
    });
  }

  function resetForm() {
    setEditingId(null);
    setForm(DEFAULT_CONNECTOR_FORM);
  }

  function buildConnectorSettings(): ConnectorSettings {
    const commonWebhook = form.webhookSecretEnv.trim() || undefined;
    if (form.type === "git") {
      return {
        repo_path: form.repoPath.trim() || undefined,
        repo_url: form.repoUrl.trim() || undefined,
        branch: form.branch.trim() || undefined,
        path_prefix: form.pathPrefix.trim() || undefined,
        include_globs: splitCSV(form.includeGlobs),
        exclude_globs: splitCSV(form.excludeGlobs),
        token_env: form.tokenEnv.trim() || undefined,
        webhook_secret_env: commonWebhook,
      };
    }
    if (form.type === "confluence") {
      return {
        base_url: form.baseUrl.trim(),
        space_key: form.spaceKey.trim(),
        api_mode: form.apiMode,
        auth_mode: form.authMode,
        email: form.email.trim() || undefined,
        token_env: form.tokenEnv.trim(),
        cql_filter: form.cqlFilter.trim() || undefined,
        webhook_secret_env: commonWebhook,
      };
    }
    return {
      base_url: form.baseUrl.trim() || "https://open.feishu.cn",
      app_id_env: form.appIdEnv.trim(),
      app_secret_env: form.appSecretEnv.trim(),
      space_id: form.spaceId.trim() || undefined,
      folder_token: form.folderToken.trim() || undefined,
      document_ids: splitCSV(form.documentIds),
      webhook_secret_env: commonWebhook,
    };
  }

  async function handleSaveConnector(e: React.FormEvent) {
    e.preventDefault();
    const scopes = splitCSV(form.aclScopes);
    const pollSec = Math.max(0, Number.parseInt(form.pollIntervalSeconds, 10) || 0);
    const payload = {
      connector_id: form.connectorId.trim(),
      type: form.type,
      name: form.name.trim() || form.connectorId.trim(),
      tenant_id: tenantId,
      kb_id: form.kbId.trim() || "default",
      acl_scopes: scopes,
      enabled: form.enabled,
      poll_interval_seconds: pollSec,
      settings: buildConnectorSettings(),
    };
    await runAction(
      editingId ? `更新企业数据源连接器（${editingId}）` : `注册企业数据源连接器（${payload.connector_id || payload.name}）`,
      async () => {
        const res = await api.upsertConnector(payload);
        resetForm();
        return res;
      },
    );
  }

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

      {/* Phase 4C: Enterprise Data Source Incremental Connectors */}
      <div className="card" data-testid="connectors-card">
        <div className="card-header">
          <h2>企业数据源增量连接器（Git / Confluence / 飞书）</h2>
          <div className="btn-row">
            <span className="muted">当前租户：{tenantId} · 已注册 {connectors.length} 个连接器</span>
            <button type="button" className="btn" onClick={() => void refresh()} disabled={busy || !canWrite}>
              刷新列表
            </button>
          </div>
        </div>

        <div className="info-strip" data-testid="connectors-security-note">
          <strong>安全提示：</strong>
          {CONNECTOR_SECURITY_NOTE_ZH}
        </div>

        {isJwtMode && !canWrite ? (
          <div className="alert warn" data-testid="connectors-rbac-notice">
            连接器管理与同步接口受严格 RBAC 保护（仅限 <strong>admin</strong> 或 <strong>sync</strong> 角色）。当前身份{" "}
            <strong>{auth.persona}</strong> 仅具备 [{roles.join(", ") || "无"}]，请在顶部切换为管理员后管理企业数据源。
          </div>
        ) : (
          <>
            <form onSubmit={(e) => void handleSaveConnector(e)} data-testid="connector-form" style={{ marginBottom: 16 }}>
              <div className="form-grid-4">
                <label className="field">
                  数据源类型
                  <select
                    data-testid="connector-type-select"
                    value={form.type}
                    onChange={(e) => handleTypeSwitch(e.target.value as ConnectorType)}
                    disabled={busy}
                  >
                    <option value="git">{CONNECTOR_TYPE_ZH.git} (git)</option>
                    <option value="confluence">{CONNECTOR_TYPE_ZH.confluence} (confluence)</option>
                    <option value="feishu">{CONNECTOR_TYPE_ZH.feishu} (feishu)</option>
                  </select>
                </label>

                <label className="field">
                  连接器 ID (connector_id)
                  <input
                    type="text"
                    data-testid="connector-id-input"
                    value={form.connectorId}
                    onChange={(e) => setForm((p) => ({ ...p, connectorId: e.target.value }))}
                    placeholder="例如 git-eng-docs"
                    disabled={busy || Boolean(editingId)}
                  />
                </label>

                <label className="field">
                  显示名称
                  <input
                    type="text"
                    data-testid="connector-name-input"
                    value={form.name}
                    onChange={(e) => setForm((p) => ({ ...p, name: e.target.value }))}
                    placeholder="例如 研发架构文档库"
                    disabled={busy}
                  />
                </label>

                <label className="field">
                  目标知识库 (kb_id)
                  <input
                    type="text"
                    data-testid="connector-kb-input"
                    value={form.kbId}
                    onChange={(e) => setForm((p) => ({ ...p, kbId: e.target.value }))}
                    placeholder="default"
                    disabled={busy}
                  />
                </label>
              </div>

              <div className="form-grid-4">
                <label className="field">
                  默认 ACL 权限范围（逗号分隔，禁止 *）
                  <input
                    type="text"
                    data-testid="connector-acl-input"
                    value={form.aclScopes}
                    onChange={(e) => setForm((p) => ({ ...p, aclScopes: e.target.value }))}
                    placeholder="engineering, public"
                    disabled={busy}
                  />
                </label>

                <label className="field">
                  Webhook 密钥环境变量名（可选）
                  <input
                    type="text"
                    data-testid="connector-webhook-env-input"
                    value={form.webhookSecretEnv}
                    onChange={(e) => setForm((p) => ({ ...p, webhookSecretEnv: e.target.value }))}
                    placeholder="例如 CONNECTOR_WEBHOOK_SECRET"
                    disabled={busy}
                  />
                </label>

                <label className="field">
                  定时轮询间隔（秒，0=仅手动/Webhook）
                  <input
                    type="number"
                    min={0}
                    data-testid="connector-poll-input"
                    value={form.pollIntervalSeconds}
                    onChange={(e) => setForm((p) => ({ ...p, pollIntervalSeconds: e.target.value }))}
                    placeholder="0 或 300"
                    disabled={busy}
                  />
                </label>

                <div className="toggle-row" style={{ margin: 0, height: 38, alignItems: "center" }}>
                  <label className="toggle-item">
                    <input
                      type="checkbox"
                      checked={form.enabled}
                      onChange={(e) => setForm((p) => ({ ...p, enabled: e.target.checked }))}
                      disabled={busy}
                    />
                    启用该连接器
                  </label>
                </div>
              </div>

              {form.type === "git" && (
                <div data-testid="connector-fields-git">
                  <div className="form-grid-3">
                    <label className="field">
                      本地仓库路径 (repo_path，与远端 URL 二选一)
                      <input
                        type="text"
                        data-testid="connector-git-repopath"
                        value={form.repoPath}
                        onChange={(e) => setForm((p) => ({ ...p, repoPath: e.target.value }))}
                        placeholder="/var/lib/knowai/repos/docs"
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      远端只读 HTTPS 地址 (repo_url)
                      <input
                        type="text"
                        data-testid="connector-git-repourl"
                        value={form.repoUrl}
                        onChange={(e) => setForm((p) => ({ ...p, repoUrl: e.target.value }))}
                        placeholder="https://github.com/org/docs.git"
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      分支 (branch，留空默认 HEAD)
                      <input
                        type="text"
                        data-testid="connector-git-branch"
                        value={form.branch}
                        onChange={(e) => setForm((p) => ({ ...p, branch: e.target.value }))}
                        placeholder="main"
                        disabled={busy}
                      />
                    </label>
                  </div>
                  <div className="form-grid-4">
                    <label className="field">
                      子目录前缀 (path_prefix)
                      <input
                        type="text"
                        value={form.pathPrefix}
                        onChange={(e) => setForm((p) => ({ ...p, pathPrefix: e.target.value }))}
                        placeholder="docs"
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      包含 Glob (include_globs)
                      <input
                        type="text"
                        value={form.includeGlobs}
                        onChange={(e) => setForm((p) => ({ ...p, includeGlobs: e.target.value }))}
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      排除 Glob (exclude_globs)
                      <input
                        type="text"
                        value={form.excludeGlobs}
                        onChange={(e) => setForm((p) => ({ ...p, excludeGlobs: e.target.value }))}
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      Token 环境变量名 (token_env)
                      <input
                        type="text"
                        data-testid="connector-git-tokenenv"
                        value={form.tokenEnv}
                        onChange={(e) => setForm((p) => ({ ...p, tokenEnv: e.target.value }))}
                        placeholder="GIT_SYNC_TOKEN"
                        disabled={busy}
                      />
                    </label>
                  </div>
                </div>
              )}

              {form.type === "confluence" && (
                <div data-testid="connector-fields-confluence">
                  <div className="form-grid-4">
                    <label className="field">
                      Confluence 服务地址 (base_url)
                      <input
                        type="text"
                        data-testid="connector-conf-baseurl"
                        value={form.baseUrl}
                        onChange={(e) => setForm((p) => ({ ...p, baseUrl: e.target.value }))}
                        placeholder="https://company.atlassian.net/wiki"
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      空间标识 (space_key)
                      <input
                        type="text"
                        data-testid="connector-conf-spacekey"
                        value={form.spaceKey}
                        onChange={(e) => setForm((p) => ({ ...p, spaceKey: e.target.value }))}
                        placeholder="ENG"
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      API 模式 (api_mode)
                      <select
                        value={form.apiMode}
                        onChange={(e) => setForm((p) => ({ ...p, apiMode: e.target.value as "v2" | "v1" }))}
                        disabled={busy}
                      >
                        <option value="v2">Cloud REST v2</option>
                        <option value="v1">Server / DC REST v1</option>
                      </select>
                    </label>
                    <label className="field">
                      鉴权方式 (auth_mode)
                      <select
                        value={form.authMode}
                        onChange={(e) => setForm((p) => ({ ...p, authMode: e.target.value as "bearer" | "basic" }))}
                        disabled={busy}
                      >
                        <option value="bearer">Bearer PAT (bearer)</option>
                        <option value="basic">Email + API Token (basic)</option>
                      </select>
                    </label>
                  </div>
                  <div className="form-grid-3">
                    <label className="field">
                      邮箱（Basic 模式必填）
                      <input
                        type="text"
                        value={form.email}
                        onChange={(e) => setForm((p) => ({ ...p, email: e.target.value }))}
                        placeholder="bot@company.com"
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      Token 环境变量名 (token_env)
                      <input
                        type="text"
                        data-testid="connector-conf-tokenenv"
                        value={form.tokenEnv}
                        onChange={(e) => setForm((p) => ({ ...p, tokenEnv: e.target.value }))}
                        placeholder="CONFLUENCE_API_TOKEN"
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      附加 CQL 过滤（可选）
                      <input
                        type="text"
                        value={form.cqlFilter}
                        onChange={(e) => setForm((p) => ({ ...p, cqlFilter: e.target.value }))}
                        placeholder='label = "published"'
                        disabled={busy}
                      />
                    </label>
                  </div>
                </div>
              )}

              {form.type === "feishu" && (
                <div data-testid="connector-fields-feishu">
                  <div className="form-grid-3">
                    <label className="field">
                      飞书开放平台地址 (base_url)
                      <input
                        type="text"
                        data-testid="connector-feishu-baseurl"
                        value={form.baseUrl}
                        onChange={(e) => setForm((p) => ({ ...p, baseUrl: e.target.value }))}
                        placeholder="https://open.feishu.cn"
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      App ID 环境变量名 (app_id_env)
                      <input
                        type="text"
                        data-testid="connector-feishu-appidenv"
                        value={form.appIdEnv}
                        onChange={(e) => setForm((p) => ({ ...p, appIdEnv: e.target.value }))}
                        placeholder="FEISHU_APP_ID"
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      App Secret 环境变量名 (app_secret_env)
                      <input
                        type="text"
                        data-testid="connector-feishu-appsecretenv"
                        value={form.appSecretEnv}
                        onChange={(e) => setForm((p) => ({ ...p, appSecretEnv: e.target.value }))}
                        placeholder="FEISHU_APP_SECRET"
                        disabled={busy}
                      />
                    </label>
                  </div>
                  <div className="form-grid-3">
                    <label className="field">
                      知识空间 ID (space_id)
                      <input
                        type="text"
                        data-testid="connector-feishu-spaceid"
                        value={form.spaceId}
                        onChange={(e) => setForm((p) => ({ ...p, spaceId: e.target.value }))}
                        placeholder="7321000000000000001"
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      云空间文件夹 Token (folder_token)
                      <input
                        type="text"
                        data-testid="connector-feishu-foldertoken"
                        value={form.folderToken}
                        onChange={(e) => setForm((p) => ({ ...p, folderToken: e.target.value }))}
                        placeholder="fldcnXXXXXX（可选）"
                        disabled={busy}
                      />
                    </label>
                    <label className="field">
                      显式 Docx 文档 ID（逗号分隔，三选一或组合）
                      <input
                        type="text"
                        data-testid="connector-feishu-docids"
                        value={form.documentIds}
                        onChange={(e) => setForm((p) => ({ ...p, documentIds: e.target.value }))}
                        placeholder="doxcnAAA, doxcnBBB"
                        disabled={busy}
                      />
                    </label>
                  </div>
                </div>
              )}

              <div className="btn-row">
                <button type="submit" className="btn primary" data-testid="btn-save-connector" disabled={busy}>
                  {editingId ? `保存修改 (${editingId})` : "注册数据源连接器"}
                </button>
                {editingId && (
                  <button type="button" className="btn" onClick={resetForm} disabled={busy}>
                    取消编辑
                  </button>
                )}
                <label className="toggle-item" style={{ marginLeft: "auto" }}>
                  <input
                    type="checkbox"
                    checked={purgeOnDelete}
                    onChange={(e) => setPurgeOnDelete(e.target.checked)}
                    disabled={busy}
                  />
                  删除连接器时同步清理已入库文档 (purge_docs)
                </label>
              </div>
            </form>

            <div className="table-wrap" data-testid="connectors-list">
              {connectors.length === 0 ? (
                <div className="muted">
                  暂未注册企业数据源连接器。可在上方填写 Git / Confluence / 飞书配置并点击「注册数据源连接器」。
                </div>
              ) : (
                <table>
                  <thead>
                    <tr>
                      <th>连接器 / 类型</th>
                      <th>目标知识库与隔离源</th>
                      <th>游标 / 已跟踪文档</th>
                      <th>上次同步状态与统计</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {connectors.map((item) => {
                      const cfg = item.config;
                      const st = item.state;
                      const sum = st.last_summary;
                      const credEntries = Object.entries(item.credential_status || {});
                      return (
                        <tr key={cfg.connector_id} data-testid={`connector-row-${cfg.connector_id}`}>
                          <td>
                            <div>
                              <strong>{cfg.name}</strong>{" "}
                              <span className="badge info">{CONNECTOR_TYPE_ZH[cfg.type] || cfg.type}</span>
                              {!cfg.enabled && <span className="badge warn" style={{ marginLeft: 4 }}>已停用</span>}
                              {(cfg.poll_interval_seconds ?? 0) > 0 && (
                                <span className="badge purple" style={{ marginLeft: 4 }}>
                                  轮询 {cfg.poll_interval_seconds}s
                                </span>
                              )}
                            </div>
                            <div className="mono muted" style={{ fontSize: 12 }}>
                              {cfg.connector_id}
                            </div>
                            {item.webhook_url && (
                              <div className="mono muted" style={{ fontSize: 11 }} title="Webhook 回调地址（需配置 webhook_secret_env 开启验签）">
                                Webhook: {item.webhook_url}
                              </div>
                            )}
                            {credEntries.length > 0 && (
                              <div className="badge-row" style={{ marginTop: 4 }}>
                                {credEntries.map(([k, ok]) => (
                                  <span key={k} className={`badge ${ok ? "ok" : "warn"}`} style={{ fontSize: 11 }}>
                                    {k.replace(/_configured$/, "")}: {ok ? "已就绪" : "未配置"}
                                  </span>
                                ))}
                              </div>
                            )}
                          </td>
                          <td>
                            <div>
                              KB: <span className="mono">{cfg.kb_id}</span>
                            </div>
                            <div className="mono muted" style={{ fontSize: 12 }}>
                              {cfg.source_system}
                            </div>
                            <div className="muted" style={{ fontSize: 12 }}>
                              ACL: {(cfg.acl_scopes || []).join(", ")}
                            </div>
                          </td>
                          <td>
                            <div className="mono" title={st.cursor || ""}>
                              {formatCursorShort(st.cursor)}
                            </div>
                            <div className="muted" style={{ fontSize: 12 }}>
                              跟踪文档数：{item.known_docs_count}
                            </div>
                          </td>
                          <td>
                            {st.last_status ? (
                              <>
                                <div>
                                  <span
                                    className={`badge ${
                                      st.last_status === "succeeded"
                                        ? "ok"
                                        : st.last_status === "failed"
                                          ? "err"
                                          : "info"
                                    }`}
                                  >
                                    {CONNECTOR_STATUS_ZH[st.last_status] || st.last_status}
                                  </span>{" "}
                                  {st.last_mode && (
                                    <span className="muted" style={{ fontSize: 12 }}>
                                      {CONNECTOR_MODE_ZH[st.last_mode] || st.last_mode}
                                    </span>
                                  )}
                                </div>
                                {sum && (
                                  <div className="muted" style={{ fontSize: 12, marginTop: 3 }}>
                                    写入 {sum.upserted_count} · 删除 {sum.deleted_count} · 未变 {sum.unchanged_count} · DLQ{" "}
                                    {sum.dlq_count}
                                  </div>
                                )}
                                {st.last_error && (
                                  <div style={{ color: "var(--red)", fontSize: 12, marginTop: 2 }}>{st.last_error}</div>
                                )}
                              </>
                            ) : (
                              <span className="muted">尚未执行同步</span>
                            )}
                          </td>
                          <td>
                            <div className="btn-row">
                              <button
                                type="button"
                                className="btn"
                                data-testid={`btn-connector-test-${cfg.connector_id}`}
                                disabled={busy}
                                onClick={() =>
                                  void runAction(`连通性测试（${cfg.connector_id}）`, () =>
                                    api.testConnector(cfg.connector_id, tenantId),
                                  )
                                }
                              >
                                测试连接
                              </button>
                              <button
                                type="button"
                                className="btn"
                                data-testid={`btn-connector-dryrun-${cfg.connector_id}`}
                                disabled={busy || !cfg.enabled}
                                onClick={() =>
                                  void runAction(`干跑预览（${cfg.connector_id}）`, () =>
                                    api.syncConnector(cfg.connector_id, { mode: "incremental", dry_run: true }, tenantId),
                                  )
                                }
                              >
                                干跑预览
                              </button>
                              <button
                                type="button"
                                className="btn primary"
                                data-testid={`btn-connector-inc-${cfg.connector_id}`}
                                disabled={busy || !cfg.enabled}
                                onClick={() =>
                                  void runAction(`增量同步（${cfg.connector_id}）`, () =>
                                    api.syncConnector(cfg.connector_id, { mode: "incremental", dry_run: false }, tenantId),
                                  )
                                }
                              >
                                增量同步
                              </button>
                              <button
                                type="button"
                                className="btn"
                                data-testid={`btn-connector-full-${cfg.connector_id}`}
                                disabled={busy || !cfg.enabled}
                                onClick={() =>
                                  void runAction(`全量对账（${cfg.connector_id}）`, () =>
                                    api.syncConnector(cfg.connector_id, { mode: "full", dry_run: false }, tenantId),
                                  )
                                }
                              >
                                全量对账
                              </button>
                              <button
                                type="button"
                                className="btn"
                                data-testid={`btn-connector-runs-${cfg.connector_id}`}
                                disabled={busy}
                                onClick={() =>
                                  void runAction(`同步历史（${cfg.connector_id}）`, () =>
                                    api.listConnectorRuns(cfg.connector_id, 20, tenantId),
                                  )
                                }
                              >
                                历史
                              </button>
                              <button
                                type="button"
                                className="btn"
                                disabled={busy}
                                onClick={() => startEditConnector(item)}
                              >
                                编辑
                              </button>
                              <button
                                type="button"
                                className="btn danger"
                                data-testid={`btn-connector-delete-${cfg.connector_id}`}
                                disabled={busy}
                                onClick={() =>
                                  void runAction(
                                    `删除连接器（${cfg.connector_id}${purgeOnDelete ? " + 清理文档" : ""}）`,
                                    () => api.deleteConnector(cfg.connector_id, purgeOnDelete, tenantId),
                                  )
                                }
                              >
                                删除
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          </>
        )}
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
          <div className="muted">点击上方连接器操作、导入、重复去重、双次对账或删除按钮后，可在此查看网关返回的完整 JSON 响应。</div>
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
