import { type ChangeEvent, useEffect, useState } from "react";
import { api } from "../api";
import { formatLifecycleZh } from "../i18n.zh";
import type { AuthState, KnowledgeBase, OverviewDocument } from "../types";

export function KnowledgeBaseManager({
  auth,
  refreshKey,
  onMutated,
}: {
  auth: AuthState;
  refreshKey: number;
  onMutated?: () => void;
}) {
  const isJwtMode = auth.mode === "jwt";
  const activeTenant = isJwtMode && auth.claims?.tenant_id ? auth.claims.tenant_id : "acme-corp";
  const userRoles = auth.claims?.roles || [];
  const canWrite = !isJwtMode || userRoles.includes("admin") || userRoles.includes("sync");

  const [tenantId, setTenantId] = useState(activeTenant);
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [selectedKbId, setSelectedKbId] = useState("default");
  const [docs, setDocs] = useState<OverviewDocument[]>([]);
  const [statusFilter, setStatusFilter] = useState<string>("all");

  // 新建知识库表单
  const [newKbId, setNewKbId] = useState("");
  const [newKbName, setNewKbName] = useState("");
  const [newKbDesc, setNewKbDesc] = useState("");
  const [newKbScopes, setNewKbScopes] = useState("engineering, public");

  // 上传文档表单
  const [uploadFilename, setUploadFilename] = useState("policy_note.md");
  const [uploadFormat, setUploadFormat] = useState("md");
  const [uploadDocId, setUploadDocId] = useState("");
  const [uploadDocFamily, setUploadDocFamily] = useState("");
  const [uploadVersion, setUploadVersion] = useState("v1.0");
  const [uploadScopes, setUploadScopes] = useState("engineering, public");
  const [uploadContent, setUploadContent] = useState("");

  const [loading, setLoading] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    if (isJwtMode && auth.claims?.tenant_id) {
      setTenantId(auth.claims.tenant_id);
    }
  }, [isJwtMode, auth.claims?.tenant_id]);

  async function loadKBs(targetTenant = tenantId) {
    setLoading(true);
    setError(null);
    try {
      const res = await api.listKBs(targetTenant);
      const list = res.knowledge_bases || [];
      setKbs(list);
      if (list.length > 0 && !list.some((k) => k.kb_id === selectedKbId)) {
        setSelectedKbId(list[0].kb_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }

  async function loadDocs(kbId = selectedKbId, status = statusFilter, targetTenant = tenantId) {
    if (!kbId) return;
    try {
      const res = await api.listKBDocuments(targetTenant, kbId, status);
      setDocs(res.documents || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  useEffect(() => {
    void loadKBs(tenantId);
  }, [tenantId, refreshKey, auth.token]);

  useEffect(() => {
    void loadDocs(selectedKbId, statusFilter, tenantId);
  }, [selectedKbId, statusFilter, tenantId, refreshKey, auth.token]);

  const selectedKb = kbs.find((k) => k.kb_id === selectedKbId) || null;

  async function handleCreateKB() {
    const kid = newKbId.trim();
    const name = newKbName.trim() || kid;
    if (!kid) {
      setError("请输入有效的知识库 ID（例如 finance-ops）。");
      return;
    }
    setBusyAction("create-kb");
    setError(null);
    setNotice(null);
    try {
      const scopes = newKbScopes
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const created = await api.createKB({
        kb_id: kid,
        tenant_id: tenantId,
        name,
        description: newKbDesc.trim(),
        default_acl_scopes: scopes.length > 0 ? scopes : ["public"],
      });
      setNotice(`已创建知识库空间「${created.kb_id}」（${created.name}）。`);
      setNewKbId("");
      setNewKbName("");
      setNewKbDesc("");
      setSelectedKbId(created.kb_id);
      setUploadScopes((created.default_acl_scopes || ["public"]).join(", "));
      await loadKBs(tenantId);
      await loadDocs(created.kb_id, statusFilter, tenantId);
      onMutated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleDeleteKB(kbId: string) {
    if (kbId === "default") return;
    setBusyAction(`delete-kb-${kbId}`);
    setError(null);
    setNotice(null);
    try {
      const res = await api.deleteKB(tenantId, kbId);
      setNotice(`已删除知识库「${kbId}」，并级联清理其下 ${String(res.deleted_docs ?? 0)} 篇文档与对应索引。`);
      if (selectedKbId === kbId) {
        setSelectedKbId("default");
      }
      await loadKBs(tenantId);
      await loadDocs("default", statusFilter, tenantId);
      onMutated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  function handleFilePicked(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploadFilename(file.name);
    const ext = file.name.split(".").pop()?.toLowerCase() || "";
    if (ext === "markdown" || ext === "md") setUploadFormat("md");
    else if (ext === "txt") setUploadFormat("txt");
    else if (ext === "csv") setUploadFormat("csv");
    else if (ext === "json") setUploadFormat("json");

    const reader = new FileReader();
    reader.onload = () => {
      setUploadContent(typeof reader.result === "string" ? reader.result : "");
    };
    reader.readAsText(file);
  }

  async function handleUploadDocument() {
    if (!uploadContent.trim()) {
      setError("请先选择本地文件或粘贴文档内容后再上传。");
      return;
    }
    setBusyAction("upload-doc");
    setError(null);
    setNotice(null);
    try {
      const scopes = uploadScopes
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const res = await api.uploadKBDocument(tenantId, selectedKbId, {
        filename: uploadFilename.trim() || `document.${uploadFormat}`,
        format: uploadFormat,
        content: uploadContent,
        doc_id: uploadDocId.trim() || undefined,
        doc_family: uploadDocFamily.trim() || undefined,
        version: uploadVersion.trim() || "v1.0",
        acl_scopes: scopes.length > 0 ? scopes : ["public"],
      });
      setNotice(
        `已上传文档「${res.doc_id}」（格式 ${res.format}）至知识库「${res.kb_id}」：发布=${String(res.published)}，写入=${res.applied}，幂等跳过=${res.dedup_skipped}。`,
      );
      setUploadDocId("");
      setUploadDocFamily("");
      await loadKBs(tenantId);
      await loadDocs(selectedKbId, statusFilter, tenantId);
      onMutated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleDeleteDoc(docId: string) {
    setBusyAction(`delete-doc-${docId}`);
    setError(null);
    setNotice(null);
    try {
      await api.deleteKBDocument(tenantId, selectedKbId, docId);
      setNotice(`已通过 EventBus 从知识库「${selectedKbId}」删除文档「${docId}」并同步清理索引。`);
      await loadKBs(tenantId);
      await loadDocs(selectedKbId, statusFilter, tenantId);
      onMutated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  return (
    <div data-testid="view-kbs">
      <div className="info-strip" data-testid="kb-rules-info">
        <strong>多知识库与多格式入库规则：</strong>
        支持上传 <span className="mono">.md</span>（按章节结构分块）、<span className="mono">.txt</span>（按段落切分）、
        <span className="mono">.csv</span>（自动保留表头并转为 Markdown 表格分块）与{" "}
        <span className="mono">.json</span>（结构化展开分块），全部经由 EventBus 异步幂等入库。
        <strong>安全提示：</strong>删除自定义知识库会<strong>级联清理其下全部文档、向量索引与图谱关系</strong>；
        <span className="mono">default</span> 默认知识库受系统保护不可删除。
      </div>

      {!canWrite && (
        <div className="alert warn" data-testid="kb-rbac-notice">
          <strong>只读 JWT 身份（{auth.persona}）：</strong>新建/删除知识库以及上传/删除文档需要{" "}
          <span className="mono">admin</span> 或 <span className="mono">sync</span> 角色；请在页面顶部切换为管理员身份。
        </div>
      )}

      {error && (
        <div className="alert err" data-testid="kb-error">
          {error}
        </div>
      )}
      {notice && (
        <div className="alert ok" data-testid="kb-notice">
          {notice}
        </div>
      )}

      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h2>知识库空间列表（共 {kbs.length} 个）</h2>
            <div className="btn-row">
              {!isJwtMode && (
                <input
                  type="text"
                  value={tenantId}
                  onChange={(e) => setTenantId(e.target.value)}
                  style={{ width: 140 }}
                  aria-label="租户 ID"
                />
              )}
              <button
                type="button"
                className="btn"
                data-testid="btn-refresh-kbs"
                onClick={() => {
                  void loadKBs(tenantId);
                  void loadDocs(selectedKbId, statusFilter, tenantId);
                }}
                disabled={loading}
              >
                刷新列表
              </button>
            </div>
          </div>

          <div className="kb-list" data-testid="kb-list">
            {kbs.map((kb) => {
              const isSelected = kb.kb_id === selectedKbId;
              return (
                <div
                  key={kb.kb_id}
                  className={`kb-card ${isSelected ? "selected" : ""}`}
                  data-testid={`kb-card-${kb.kb_id}`}
                  onClick={() => {
                    setSelectedKbId(kb.kb_id);
                    setUploadScopes((kb.default_acl_scopes || ["public"]).join(", "));
                  }}
                >
                  <div className="card-header" style={{ marginBottom: 6 }}>
                    <div>
                      <strong>{kb.name}</strong>{" "}
                      <span className="mono muted" style={{ fontSize: 12 }}>
                        ({kb.kb_id})
                      </span>
                      {kb.kb_id === "default" && (
                        <span className="badge" style={{ marginLeft: 6, fontSize: 10 }}>
                          默认空间（不可删除）
                        </span>
                      )}
                    </div>
                    <div className="btn-row">
                      <span className="badge info">{kb.doc_count} 篇文档</span>
                      <span className="badge purple">{kb.chunk_count} 个分块</span>
                      {kb.kb_id !== "default" && (
                        <button
                          type="button"
                          className="btn danger"
                          data-testid={`btn-delete-kb-${kb.kb_id}`}
                          title="删除自定义知识库并级联清理其下全部文档与索引"
                          disabled={!canWrite || busyAction !== null}
                          onClick={(ev) => {
                            ev.stopPropagation();
                            void handleDeleteKB(kb.kb_id);
                          }}
                        >
                          删除知识库（级联清理）
                        </button>
                      )}
                    </div>
                  </div>
                  {kb.description && (
                    <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>
                      {kb.description}
                    </div>
                  )}
                  <div className="badge-row">
                    <span className="badge ok">生效: {kb.lifecycle_counts?.active ?? 0}</span>
                    <span className="badge warn">冲突: {kb.lifecycle_counts?.conflicted ?? 0}</span>
                    <span className="badge err">已废弃: {kb.lifecycle_counts?.deprecated ?? 0}</span>
                    <span className="badge">默认 ACL: {(kb.default_acl_scopes || []).join(", ")}</span>
                  </div>
                </div>
              );
            })}
            {kbs.length === 0 && <div className="muted">当前租户 {tenantId} 暂无知识库空间。</div>}
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h2>新建知识库空间</h2>
          </div>
          <div className="form-grid">
            <label className="field">
              知识库 ID（英文短标识 slug）
              <input
                type="text"
                data-testid="input-new-kb-id"
                placeholder="例如 finance-ops"
                value={newKbId}
                onChange={(e) => setNewKbId(e.target.value)}
                disabled={!canWrite}
              />
            </label>
            <label className="field">
              展示名称
              <input
                type="text"
                data-testid="input-new-kb-name"
                placeholder="例如 财务与 SLA 规范库"
                value={newKbName}
                onChange={(e) => setNewKbName(e.target.value)}
                disabled={!canWrite}
              />
            </label>
          </div>
          <label className="field" style={{ marginBottom: 10 }}>
            用途描述
            <input
              type="text"
              data-testid="input-new-kb-desc"
              placeholder="例如 报价表、SLA 服务协议与资金操作手册"
              value={newKbDesc}
              onChange={(e) => setNewKbDesc(e.target.value)}
              disabled={!canWrite}
            />
          </label>
          <label className="field" style={{ marginBottom: 12 }}>
            默认 ACL 权限范围（英文逗号分隔）
            <input
              type="text"
              data-testid="input-new-kb-scopes"
              value={newKbScopes}
              onChange={(e) => setNewKbScopes(e.target.value)}
              disabled={!canWrite}
            />
          </label>
          <button
            type="button"
            className="btn primary"
            data-testid="btn-create-kb"
            disabled={!canWrite || busyAction !== null}
            onClick={() => void handleCreateKB()}
          >
            {busyAction === "create-kb" ? "创建中..." : "创建知识库"}
          </button>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h2>
            上传文档至「<span className="mono">{selectedKbId}</span>」
            {selectedKb ? `（${selectedKb.name}）` : ""}
          </h2>
          <span className="badge info">支持 .md / .txt / .csv / .json → EventBus 异步同步</span>
        </div>

        <div className="form-grid-3">
          <label className="field">
            选择本地文件（.md / .txt / .csv / .json）
            <input
              type="file"
              data-testid="input-upload-file"
              accept=".md,.markdown,.txt,.csv,.json"
              onChange={handleFilePicked}
              disabled={!canWrite}
            />
          </label>
          <label className="field">
            文件名
            <input
              type="text"
              data-testid="input-upload-filename"
              value={uploadFilename}
              onChange={(e) => setUploadFilename(e.target.value)}
              disabled={!canWrite}
            />
          </label>
          <label className="field">
            解析格式
            <select
              data-testid="select-upload-format"
              value={uploadFormat}
              onChange={(e) => setUploadFormat(e.target.value)}
              disabled={!canWrite}
            >
              <option value="md">Markdown 文档 (.md)</option>
              <option value="txt">纯文本 (.txt)</option>
              <option value="csv">CSV 表格 (.csv · 保留表头分块)</option>
              <option value="json">结构化 JSON (.json)</option>
            </select>
          </label>
        </div>

        <div className="form-grid-4" style={{ marginTop: 10 }}>
          <label className="field">
            文档 ID（可选）
            <input
              type="text"
              data-testid="input-upload-doc-id"
              placeholder="留空自动生成"
              value={uploadDocId}
              onChange={(e) => setUploadDocId(e.target.value)}
              disabled={!canWrite}
            />
          </label>
          <label className="field">
            文档族 Family（可选，同族支持版本替代）
            <input
              type="text"
              data-testid="input-upload-doc-family"
              placeholder="例如 policy-retention"
              value={uploadDocFamily}
              onChange={(e) => setUploadDocFamily(e.target.value)}
              disabled={!canWrite}
            />
          </label>
          <label className="field">
            版本号
            <input
              type="text"
              data-testid="input-upload-version"
              value={uploadVersion}
              onChange={(e) => setUploadVersion(e.target.value)}
              disabled={!canWrite}
            />
          </label>
          <label className="field">
            ACL 权限范围（逗号分隔）
            <input
              type="text"
              data-testid="input-upload-acl-scopes"
              value={uploadScopes}
              onChange={(e) => setUploadScopes(e.target.value)}
              disabled={!canWrite}
            />
          </label>
        </div>

        <label className="field" style={{ marginTop: 10, marginBottom: 12 }}>
          文档正文内容（选择本地文件自动读取，或直接粘贴）
          <textarea
            data-testid="input-upload-content"
            style={{ minHeight: 110, fontFamily: "var(--mono)", fontSize: 13 }}
            placeholder="在此粘贴 Markdown、TXT、CSV 或 JSON 内容，或通过上方按钮选择本地文件..."
            value={uploadContent}
            onChange={(e) => setUploadContent(e.target.value)}
            disabled={!canWrite}
          />
        </label>

        <button
          type="button"
          className="btn primary"
          data-testid="btn-upload-doc"
          disabled={!canWrite || busyAction !== null}
          onClick={() => void handleUploadDocument()}
        >
          {busyAction === "upload-doc" ? "正在经 EventBus 上传..." : `上传文档至「${selectedKbId}」`}
        </button>
      </div>

      <div className="card">
        <div className="card-header">
          <h3>
            知识库「<span className="mono">{selectedKbId}</span>」文档列表（共 {docs.length} 篇）
          </h3>
          <div className="btn-row">
            <label className="auth-label">
              生命周期筛选
              <select
                data-testid="select-kb-doc-status"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                <option value="all">全部状态</option>
                <option value="active">生效中 (active)</option>
                <option value="deprecated">已废弃 (deprecated)</option>
                <option value="conflicted">存在冲突 (conflicted)</option>
              </select>
            </label>
          </div>
        </div>

        <div className="table-scroll-hint">窄屏下表格支持左右滑动查看完整列 ↔</div>
        <div className="table-wrap">
          <table data-testid="kb-docs-table">
            <thead>
              <tr>
                <th>文档 ID</th>
                <th>文档族</th>
                <th>版本</th>
                <th>格式</th>
                <th className="num">分块数</th>
                <th>ACL 权限</th>
                <th>生命周期</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {docs.map((d) => (
                <tr key={d.doc_id} data-testid={`kb-doc-row-${d.doc_id}`}>
                  <td className="mono">{d.doc_id}</td>
                  <td className="mono muted">{d.doc_family}</td>
                  <td className="mono">{d.version}</td>
                  <td>
                    <span className="badge info">{d.source_format || "md"}</span>
                  </td>
                  <td className="num">{d.chunk_count}</td>
                  <td className="mono" style={{ fontSize: 12 }}>
                    {d.acl_scopes.join(", ")}
                  </td>
                  <td>
                    <span
                      className={`badge ${
                        d.lifecycle_status === "active"
                          ? "ok"
                          : d.lifecycle_status === "conflicted"
                            ? "warn"
                            : "err"
                      }`}
                    >
                      {formatLifecycleZh(d.lifecycle_status)}
                    </span>
                  </td>
                  <td>
                    <button
                      type="button"
                      className="btn danger"
                      data-testid={`btn-delete-doc-${d.doc_id}`}
                      disabled={!canWrite || busyAction !== null}
                      onClick={() => void handleDeleteDoc(d.doc_id)}
                    >
                      删除
                    </button>
                  </td>
                </tr>
              ))}
              {docs.length === 0 && (
                <tr>
                  <td colSpan={8} className="muted">
                    知识库「{selectedKbId}」在当前筛选状态（{statusFilter}）下暂无文档。
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
