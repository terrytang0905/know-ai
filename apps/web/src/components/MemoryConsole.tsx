import { useEffect, useState } from "react";
import { api } from "../api";
import type { AuthState, MemoryItem, MemorySearchResponse } from "../types";

export function MemoryConsole({
  auth,
  refreshKey,
  onMutated,
}: {
  auth: AuthState;
  refreshKey: number;
  onMutated?: () => void;
}) {
  const isJwtMode = auth.mode === "jwt";
  const jwtTenant = auth.claims?.tenant_id || "";
  const jwtSub = auth.claims?.sub || "";

  const [devTenantId, setDevTenantId] = useState("acme-corp");
  const [devUserId, setDevUserId] = useState("dev-user");
  const tenantId = isJwtMode && jwtTenant ? jwtTenant : devTenantId;
  const userId = isJwtMode && jwtSub ? jwtSub : devUserId;

  // Write form state
  const [memoryType, setMemoryType] = useState("profile");
  const [memoryKey, setMemoryKey] = useState("");
  const [importance, setImportance] = useState("0.8");
  const [ttlSeconds, setTtlSeconds] = useState("");
  const [sessionId, setSessionId] = useState("");
  const [content, setContent] = useState("");

  // Search state
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResult, setSearchResult] = useState<MemorySearchResponse | null>(null);

  // List & filter state
  const [memories, setMemories] = useState<MemoryItem[]>([]);
  const [statusFilter, setStatusFilter] = useState("all");
  const [typeFilter, setTypeFilter] = useState("all");

  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    if (isJwtMode) {
      setSearchResult(null);
      setNotice(null);
      setError(null);
    }
  }, [isJwtMode, jwtTenant, jwtSub, auth.token]);

  async function loadMemories(t = tenantId, u = userId, st = statusFilter, mt = typeFilter) {
    if (!t || !u) return;
    setError(null);
    try {
      const res = await api.listMemories(t, u, { status: st, memory_type: mt });
      setMemories(res.memories || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  useEffect(() => {
    void loadMemories(tenantId, userId, statusFilter, typeFilter);
  }, [tenantId, userId, statusFilter, typeFilter, refreshKey, auth.token]);

  async function handleWriteMemory() {
    if (!content.trim()) {
      setError("Please enter memory content.");
      return;
    }
    setBusyAction("write");
    setError(null);
    setNotice(null);
    try {
      const parsedImp = Number.parseFloat(importance);
      const parsedTtl = ttlSeconds.trim() ? Number.parseInt(ttlSeconds.trim(), 10) : undefined;
      const res = await api.writeMemory(tenantId, userId, {
        memory_type: memoryType,
        memory_key: memoryKey.trim() || undefined,
        content: content.trim(),
        importance: Number.isFinite(parsedImp) ? parsedImp : 0.5,
        ttl_seconds: parsedTtl && parsedTtl > 0 ? parsedTtl : undefined,
        session_id: sessionId.trim() || undefined,
      });
      if (res.deduplicated) {
        setNotice(`Deduplicated: active memory ${res.memory.memory_id} already exists with identical content (0 duplicate writes).`);
      } else if (res.superseded_memory_ids.length > 0) {
        setNotice(
          `Created ${res.memory.memory_id} and superseded previous key "${res.memory.memory_key}" record(s): ${res.superseded_memory_ids.join(", ")}.`,
        );
      } else {
        setNotice(`Created ${res.memory.memory_type} memory ${res.memory.memory_id}.`);
      }
      await loadMemories(tenantId, userId, statusFilter, typeFilter);
      onMutated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleSearch() {
    if (!searchQuery.trim()) {
      setError("Please enter a memory search query.");
      return;
    }
    setBusyAction("search");
    setError(null);
    try {
      const res = await api.searchMemories(tenantId, userId, {
        query: searchQuery.trim(),
        top_k: 5,
      });
      setSearchResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleConsolidate() {
    setBusyAction("consolidate");
    setError(null);
    setNotice(null);
    try {
      const res = await api.consolidateMemories(tenantId, userId);
      setNotice(
        `Consolidated memories for ${res.user_id}: expired=${res.expired_count}, deduped=${res.deduped_count}, rolled_up=${res.rolled_up_count}, summaries_created=${res.created_summary_ids.length}.`,
      );
      await loadMemories(tenantId, userId, statusFilter, typeFilter);
      onMutated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleForget(memoryId: string) {
    setBusyAction(`forget-${memoryId}`);
    setError(null);
    setNotice(null);
    try {
      await api.forgetMemory(tenantId, userId, memoryId);
      setNotice(`Explicitly forgot memory ${memoryId} across vector and graph stores.`);
      await loadMemories(tenantId, userId, statusFilter, typeFilter);
      if (searchResult) {
        setSearchResult({
          ...searchResult,
          hits: searchResult.hits.filter((h) => h.memory_id !== memoryId),
        });
      }
      onMutated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  return (
    <div data-testid="view-memory">
      <div className="alert ok" data-testid="memory-identity-banner">
        <strong>Isolated Agent Memory Namespace:</strong>{" "}
        <span className="mono">tenant_id={tenantId}</span> ·{" "}
        <span className="mono" data-testid="memory-active-user">user_id={userId}</span>
        {isJwtMode && (
          <span className="muted" style={{ marginLeft: 8, fontSize: 12 }}>
            (Pinned server-side to verified JWT sub claim — switch JWT Persona in top bar to verify strict cross-user isolation)
          </span>
        )}
      </div>

      {error && (
        <div className="alert err" data-testid="memory-error">
          {error}
        </div>
      )}
      {notice && (
        <div className="alert ok" data-testid="memory-notice">
          {notice}
        </div>
      )}

      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h2>Write Layered Memory</h2>
            <span className="badge info">Dedup + Key Superseding</span>
          </div>

          {!isJwtMode && (
            <div className="form-grid" style={{ marginBottom: 10 }}>
              <label className="field">
                Tenant ID
                <input type="text" value={devTenantId} onChange={(e) => setDevTenantId(e.target.value)} />
              </label>
              <label className="field">
                User ID
                <input type="text" value={devUserId} onChange={(e) => setDevUserId(e.target.value)} />
              </label>
            </div>
          )}

          <div className="form-grid-3">
            <label className="field">
              Memory Type
              <select
                data-testid="select-memory-type"
                value={memoryType}
                onChange={(e) => setMemoryType(e.target.value)}
              >
                <option value="profile">Profile (preferences)</option>
                <option value="semantic">Semantic (facts/knowledge)</option>
                <option value="episodic">Episodic (session events)</option>
              </select>
            </label>
            <label className="field">
              Canonical Key (optional, enables superseding)
              <input
                type="text"
                data-testid="input-memory-key"
                placeholder="e.g. report_tz"
                value={memoryKey}
                onChange={(e) => setMemoryKey(e.target.value)}
              />
            </label>
            <label className="field">
              Importance (0.0–1.0)
              <input
                type="text"
                data-testid="input-memory-importance"
                value={importance}
                onChange={(e) => setImportance(e.target.value)}
              />
            </label>
          </div>

          <div className="form-grid">
            <label className="field">
              TTL Seconds (optional)
              <input
                type="text"
                data-testid="input-memory-ttl"
                placeholder="e.g. 3600"
                value={ttlSeconds}
                onChange={(e) => setTtlSeconds(e.target.value)}
              />
            </label>
            <label className="field">
              Session ID (optional)
              <input
                type="text"
                data-testid="input-memory-session"
                placeholder="e.g. sess-ops-1"
                value={sessionId}
                onChange={(e) => setSessionId(e.target.value)}
              />
            </label>
          </div>

          <label className="field" style={{ marginBottom: 12 }}>
            Memory Content
            <textarea
              data-testid="input-memory-content"
              placeholder="e.g. User prefers scheduled reports in Asia/Shanghai timezone."
              value={content}
              onChange={(e) => setContent(e.target.value)}
            />
          </label>

          <div className="btn-row">
            <button
              type="button"
              className="btn primary"
              data-testid="btn-write-memory"
              disabled={busyAction !== null}
              onClick={() => void handleWriteMemory()}
            >
              {busyAction === "write" ? "Writing..." : "Write Memory"}
            </button>
            <button
              type="button"
              className="btn"
              data-testid="btn-consolidate-memory"
              disabled={busyAction !== null}
              onClick={() => void handleConsolidate()}
            >
              {busyAction === "consolidate" ? "Consolidating..." : "Consolidate Memories"}
            </button>
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h2>Hybrid Memory Search</h2>
            <span className="badge purple">Lexical + Vector + Decay + Importance</span>
          </div>

          <label className="field" style={{ marginBottom: 10 }}>
            Search Query
            <input
              type="text"
              data-testid="input-memory-search"
              placeholder="e.g. What is my preferred report timezone?"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") void handleSearch();
              }}
            />
          </label>

          <div className="btn-row" style={{ marginBottom: 12 }}>
            <button
              type="button"
              className="btn primary"
              data-testid="btn-search-memory"
              disabled={busyAction !== null}
              onClick={() => void handleSearch()}
            >
              {busyAction === "search" ? "Searching..." : "Search My Memories"}
            </button>
          </div>

          {searchResult && (
            <div data-testid="memory-search-results">
              <div className="muted mono" style={{ fontSize: 12, marginBottom: 8 }}>
                hits={searchResult.hits.length} / candidates={searchResult.total_candidates} · {searchResult.latency_ms.toFixed(2)}ms
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Memory</th>
                      <th className="num">Lex</th>
                      <th className="num">Vec</th>
                      <th className="num">Rec</th>
                      <th className="num">Imp</th>
                      <th className="num">Final</th>
                    </tr>
                  </thead>
                  <tbody>
                    {searchResult.hits.map((h) => (
                      <tr key={h.memory_id} data-testid={`memory-hit-${h.memory_id}`}>
                        <td>
                          <div className="mono" style={{ fontSize: 11 }}>
                            {h.memory_id} · <span className="badge info">{h.memory_type}</span>
                            {h.memory_key ? ` · key=${h.memory_key}` : ""}
                          </div>
                          <div>{h.content}</div>
                        </td>
                        <td className="num">{h.lexical_score.toFixed(3)}</td>
                        <td className="num">{h.vector_score.toFixed(3)}</td>
                        <td className="num">{h.recency_score.toFixed(3)}</td>
                        <td className="num">{h.importance_score.toFixed(2)}</td>
                        <td className="num">
                          <strong>{h.final_score.toFixed(3)}</strong>
                        </td>
                      </tr>
                    ))}
                    {searchResult.hits.length === 0 && (
                      <tr>
                        <td colSpan={6} className="muted">
                          No active matching memories for {userId}.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h3>
            Stored Memories for <span className="mono">{userId}</span> ({memories.length})
          </h3>
          <div className="btn-row">
            <label className="auth-label">
              Type
              <select
                data-testid="select-memory-type-filter"
                value={typeFilter}
                onChange={(e) => setTypeFilter(e.target.value)}
              >
                <option value="all">All Types</option>
                <option value="profile">Profile</option>
                <option value="semantic">Semantic</option>
                <option value="episodic">Episodic</option>
              </select>
            </label>
            <label className="auth-label">
              Status
              <select
                data-testid="select-memory-status-filter"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                <option value="all">All Statuses</option>
                <option value="active">Active</option>
                <option value="superseded">Superseded</option>
                <option value="expired">Expired</option>
              </select>
            </label>
            <button
              type="button"
              className="btn"
              onClick={() => void loadMemories(tenantId, userId, statusFilter, typeFilter)}
            >
              Refresh
            </button>
          </div>
        </div>

        <div className="table-wrap">
          <table data-testid="memory-table">
            <thead>
              <tr>
                <th>ID &amp; Key</th>
                <th>Type</th>
                <th>Content</th>
                <th className="num">Imp</th>
                <th>Status</th>
                <th>Updated</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {memories.map((m) => (
                <tr key={m.memory_id} data-testid={`memory-row-${m.memory_id}`}>
                  <td>
                    <div className="mono" style={{ fontSize: 12 }}>{m.memory_id}</div>
                    {m.memory_key && <div className="mono muted" style={{ fontSize: 11 }}>key: {m.memory_key}</div>}
                    {m.session_id && <div className="mono muted" style={{ fontSize: 11 }}>sess: {m.session_id}</div>}
                  </td>
                  <td>
                    <span className="badge info">{m.memory_type}</span>
                  </td>
                  <td>
                    <div>{m.content}</div>
                    {m.superseded_by && (
                      <div className="mono muted" style={{ fontSize: 11 }}>
                        superseded_by: {m.superseded_by}
                      </div>
                    )}
                    {m.expires_at && (
                      <div className="mono muted" style={{ fontSize: 11 }}>
                        expires_at: {m.expires_at}
                      </div>
                    )}
                  </td>
                  <td className="num">{m.importance.toFixed(2)}</td>
                  <td>
                    <span
                      className={`badge ${
                        m.status === "active"
                          ? "ok"
                          : m.status === "superseded"
                            ? "warn"
                            : "err"
                      }`}
                    >
                      {m.status}
                    </span>
                  </td>
                  <td className="mono muted" style={{ fontSize: 11 }}>
                    {m.updated_at}
                  </td>
                  <td>
                    <button
                      type="button"
                      className="btn danger"
                      data-testid={`btn-forget-${m.memory_id}`}
                      disabled={busyAction !== null}
                      onClick={() => void handleForget(m.memory_id)}
                    >
                      Forget
                    </button>
                  </td>
                </tr>
              ))}
              {memories.length === 0 && (
                <tr>
                  <td colSpan={7} className="muted">
                    No memories stored for {userId} matching current filters.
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
