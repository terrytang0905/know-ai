import { type ChangeEvent, useEffect, useState } from "react";
import { api } from "../api";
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

  // Create KB form
  const [newKbId, setNewKbId] = useState("");
  const [newKbName, setNewKbName] = useState("");
  const [newKbDesc, setNewKbDesc] = useState("");
  const [newKbScopes, setNewKbScopes] = useState("engineering, public");

  // Upload doc form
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
      setError("Please provide a valid kb_id (e.g. finance-ops).");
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
      setNotice(`Created knowledge base "${created.kb_id}" (${created.name}).`);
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
      setNotice(`Deleted knowledge base "${kbId}" (cascade-deleted ${String(res.deleted_docs ?? 0)} documents).`);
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
      setError("Please select a file or paste document content before uploading.");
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
        `Uploaded "${res.doc_id}" (${res.format}) into KB "${res.kb_id}" — published=${String(res.published)}, applied=${res.applied}, dedup_skipped=${res.dedup_skipped}.`,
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
      setNotice(`Deleted document "${docId}" from KB "${selectedKbId}" via EventBus.`);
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
      {!canWrite && (
        <div className="alert warn" data-testid="kb-rbac-notice">
          <strong>Read-only JWT Persona ({auth.persona}):</strong> Creating/deleting Knowledge Bases and uploading documents require{" "}
          <span className="mono">admin</span> or <span className="mono">sync</span> role.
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
            <h2>Knowledge Base Spaces ({kbs.length})</h2>
            <div className="btn-row">
              {!isJwtMode && (
                <input
                  type="text"
                  value={tenantId}
                  onChange={(e) => setTenantId(e.target.value)}
                  style={{ width: 140 }}
                  aria-label="Tenant ID"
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
                Refresh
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
                    </div>
                    <div className="btn-row">
                      <span className="badge info">{kb.doc_count} docs</span>
                      <span className="badge purple">{kb.chunk_count} chunks</span>
                      {kb.kb_id !== "default" && (
                        <button
                          type="button"
                          className="btn danger"
                          data-testid={`btn-delete-kb-${kb.kb_id}`}
                          disabled={!canWrite || busyAction !== null}
                          onClick={(ev) => {
                            ev.stopPropagation();
                            void handleDeleteKB(kb.kb_id);
                          }}
                        >
                          Delete KB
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
                    <span className="badge ok">active: {kb.lifecycle_counts?.active ?? 0}</span>
                    <span className="badge warn">conflicted: {kb.lifecycle_counts?.conflicted ?? 0}</span>
                    <span className="badge err">deprecated: {kb.lifecycle_counts?.deprecated ?? 0}</span>
                    <span className="badge">acl: {(kb.default_acl_scopes || []).join(", ")}</span>
                  </div>
                </div>
              );
            })}
            {kbs.length === 0 && <div className="muted">No knowledge bases found for tenant {tenantId}.</div>}
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h2>Create Knowledge Base Space</h2>
          </div>
          <div className="form-grid">
            <label className="field">
              KB ID (slug)
              <input
                type="text"
                data-testid="input-new-kb-id"
                placeholder="finance-ops"
                value={newKbId}
                onChange={(e) => setNewKbId(e.target.value)}
                disabled={!canWrite}
              />
            </label>
            <label className="field">
              Display Name
              <input
                type="text"
                data-testid="input-new-kb-name"
                placeholder="Finance Operations"
                value={newKbName}
                onChange={(e) => setNewKbName(e.target.value)}
                disabled={!canWrite}
              />
            </label>
          </div>
          <label className="field" style={{ marginBottom: 10 }}>
            Description
            <input
              type="text"
              data-testid="input-new-kb-desc"
              placeholder="Pricing tables, SLA policies, and treasury runbooks"
              value={newKbDesc}
              onChange={(e) => setNewKbDesc(e.target.value)}
              disabled={!canWrite}
            />
          </label>
          <label className="field" style={{ marginBottom: 12 }}>
            Default ACL Scopes (comma-separated)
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
            {busyAction === "create-kb" ? "Creating..." : "Create Knowledge Base"}
          </button>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h2>
            Upload Document into <span className="mono">{selectedKbId}</span>
            {selectedKb ? ` (${selectedKb.name})` : ""}
          </h2>
          <span className="badge info">Formats: .md, .txt, .csv, .json → EventBus Sync</span>
        </div>

        <div className="form-grid-3">
          <label className="field">
            Pick File (.md / .txt / .csv / .json)
            <input
              type="file"
              data-testid="input-upload-file"
              accept=".md,.markdown,.txt,.csv,.json"
              onChange={handleFilePicked}
              disabled={!canWrite}
            />
          </label>
          <label className="field">
            Filename
            <input
              type="text"
              data-testid="input-upload-filename"
              value={uploadFilename}
              onChange={(e) => setUploadFilename(e.target.value)}
              disabled={!canWrite}
            />
          </label>
          <label className="field">
            Format
            <select
              data-testid="select-upload-format"
              value={uploadFormat}
              onChange={(e) => setUploadFormat(e.target.value)}
              disabled={!canWrite}
            >
              <option value="md">Markdown (.md)</option>
              <option value="txt">Plain Text (.txt)</option>
              <option value="csv">CSV Table (.csv)</option>
              <option value="json">Structured JSON (.json)</option>
            </select>
          </label>
        </div>

        <div className="form-grid-4" style={{ marginTop: 10 }}>
          <label className="field">
            Doc ID (optional)
            <input
              type="text"
              data-testid="input-upload-doc-id"
              placeholder="auto-generated"
              value={uploadDocId}
              onChange={(e) => setUploadDocId(e.target.value)}
              disabled={!canWrite}
            />
          </label>
          <label className="field">
            Doc Family (optional)
            <input
              type="text"
              data-testid="input-upload-doc-family"
              placeholder="policy-family"
              value={uploadDocFamily}
              onChange={(e) => setUploadDocFamily(e.target.value)}
              disabled={!canWrite}
            />
          </label>
          <label className="field">
            Version
            <input
              type="text"
              data-testid="input-upload-version"
              value={uploadVersion}
              onChange={(e) => setUploadVersion(e.target.value)}
              disabled={!canWrite}
            />
          </label>
          <label className="field">
            ACL Scopes (comma-separated)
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
          Document Content (file contents or inline paste)
          <textarea
            data-testid="input-upload-content"
            style={{ minHeight: 110, fontFamily: "var(--mono)", fontSize: 13 }}
            placeholder="Paste Markdown, TXT, CSV, or JSON content here, or choose a local file above..."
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
          {busyAction === "upload-doc" ? "Uploading via EventBus..." : `Upload into ${selectedKbId}`}
        </button>
      </div>

      <div className="card">
        <div className="card-header">
          <h3>
            Documents in <span className="mono">{selectedKbId}</span> ({docs.length})
          </h3>
          <div className="btn-row">
            <label className="auth-label">
              Lifecycle Filter
              <select
                data-testid="select-kb-doc-status"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                <option value="all">All Statuses</option>
                <option value="active">Active</option>
                <option value="deprecated">Deprecated</option>
                <option value="conflicted">Conflicted</option>
              </select>
            </label>
          </div>
        </div>

        <div className="table-wrap">
          <table data-testid="kb-docs-table">
            <thead>
              <tr>
                <th>Doc ID</th>
                <th>Family</th>
                <th>Version</th>
                <th>Format</th>
                <th className="num">Chunks</th>
                <th>ACL Scopes</th>
                <th>Status</th>
                <th>Action</th>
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
                      {d.lifecycle_status}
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
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
              {docs.length === 0 && (
                <tr>
                  <td colSpan={8} className="muted">
                    No documents in KB &quot;{selectedKbId}&quot; matching filter &quot;{statusFilter}&quot;.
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
