import { useEffect, useState } from "react";
import { api } from "../api";
import { MEMORY_TYPE_ZH, formatLifecycleZh } from "../i18n.zh";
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

  // 写入记忆表单状态
  const [memoryType, setMemoryType] = useState("profile");
  const [memoryKey, setMemoryKey] = useState("");
  const [importance, setImportance] = useState("0.8");
  const [ttlSeconds, setTtlSeconds] = useState("");
  const [sessionId, setSessionId] = useState("");
  const [content, setContent] = useState("");

  // 混合检索状态
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResult, setSearchResult] = useState<MemorySearchResponse | null>(null);

  // 列表与筛选状态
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
      setError("请输入要写入的记忆内容。");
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
        setNotice(`幂等去重：生效记忆 ${res.memory.memory_id} 已存在相同内容（0 次重复写入）。`);
      } else if (res.superseded_memory_ids.length > 0) {
        setNotice(
          `已写入记忆 ${res.memory.memory_id}，并自动覆写同规范键「${res.memory.memory_key}」的旧记录：${res.superseded_memory_ids.join(", ")}。`,
        );
      } else {
        setNotice(`已写入 ${MEMORY_TYPE_ZH[res.memory.memory_type] || res.memory.memory_type} 记忆 ${res.memory.memory_id}。`);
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
      setError("请输入记忆检索查询词。");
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
        `已完成用户 ${res.user_id} 的记忆归并：清理过期=${res.expired_count}，去重=${res.deduped_count}，汇总情景=${res.rolled_up_count}，生成摘要=${res.created_summary_ids.length}。`,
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
      setNotice(`已从向量存储与图存储中永久遗忘记忆 ${memoryId}。`);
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
        <strong>用户级隔离记忆空间：</strong>{" "}
        <span className="mono">租户={tenantId}</span> ·{" "}
        <span className="mono" data-testid="memory-active-user">用户={userId}</span>
        {isJwtMode && (
          <span className="muted" style={{ marginLeft: 8, fontSize: 12 }}>
            （服务端强制绑定已签名 JWT 的 sub 身份——可在页面顶部切换演示身份验证严格跨用户隔离）
          </span>
        )}
      </div>

      <div className="info-strip">
        <strong>分层记忆机制说明：</strong>
        支持<strong>画像偏好 (profile)</strong>、<strong>语义事实 (semantic)</strong> 与<strong>会话情景 (episodic)</strong>三层存储。
        填写相同<strong>规范键 (Canonical Key)</strong> 写入新记忆时会自动将旧记录标记为 <span className="mono">superseded</span> 并记录图谱演进边；
        <strong>执行记忆归并 (Consolidate)</strong> 会清理超期 TTL 记忆并将同会话情景汇总为摘要；
        <strong>永久遗忘 (Forget)</strong> 会同步从向量存储与图存储彻底移除。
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
            <h2>写入分层记忆</h2>
            <span className="badge info">幂等去重 + 同键自动覆写</span>
          </div>

          {!isJwtMode && (
            <div className="form-grid" style={{ marginBottom: 10 }}>
              <label className="field">
                租户 ID
                <input type="text" value={devTenantId} onChange={(e) => setDevTenantId(e.target.value)} />
              </label>
              <label className="field">
                用户 ID
                <input type="text" value={devUserId} onChange={(e) => setDevUserId(e.target.value)} />
              </label>
            </div>
          )}

          <div className="form-grid-3" data-testid="memory-write-row-1">
            <label className="field">
              记忆类型
              <select
                data-testid="select-memory-type"
                value={memoryType}
                onChange={(e) => setMemoryType(e.target.value)}
              >
                <option value="profile">画像偏好 (profile)</option>
                <option value="semantic">语义事实 (semantic)</option>
                <option value="episodic">会话情景 (episodic)</option>
              </select>
            </label>
            <label className="field" title="规范键 (Canonical Key)：可选，写入相同 Key 时会自动将旧记录标记为 superseded 覆写">
              规范键 Key（可选）
              <input
                type="text"
                data-testid="input-memory-key"
                placeholder="例如 report_tz"
                value={memoryKey}
                onChange={(e) => setMemoryKey(e.target.value)}
              />
            </label>
            <label className="field" title="记忆重要度权重（0.0–1.0），参与混合检索综合打分">
              重要度 (0.0–1.0)
              <input
                type="text"
                data-testid="input-memory-importance"
                value={importance}
                onChange={(e) => setImportance(e.target.value)}
              />
            </label>
          </div>

          <div className="form-grid">
            <label className="field" title="可选过期时间（秒），超期后归并任务会自动清理">
              过期时间 TTL 秒（可选）
              <input
                type="text"
                data-testid="input-memory-ttl"
                placeholder="例如 3600"
                value={ttlSeconds}
                onChange={(e) => setTtlSeconds(e.target.value)}
              />
            </label>
            <label className="field" title="会话标识，用于情景记忆按会话归并摘要">
              会话 ID（可选）
              <input
                type="text"
                data-testid="input-memory-session"
                placeholder="例如 sess-ops-1"
                value={sessionId}
                onChange={(e) => setSessionId(e.target.value)}
              />
            </label>
          </div>

          <label className="field" style={{ marginBottom: 12 }}>
            记忆内容
            <textarea
              data-testid="input-memory-content"
              placeholder="例如：用户偏好每日巡检报告统一使用 Asia/Shanghai 时区输出。"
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
              {busyAction === "write" ? "写入中..." : "写入记忆"}
            </button>
            <button
              type="button"
              className="btn"
              data-testid="btn-consolidate-memory"
              title="清理已过期 TTL 记忆并汇总同会话的短期情景记忆"
              disabled={busyAction !== null}
              onClick={() => void handleConsolidate()}
            >
              {busyAction === "consolidate" ? "归并中..." : "执行记忆归并 (Consolidate)"}
            </button>
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h2>混合记忆检索</h2>
            <span className="badge purple">词法 + 向量 + 时效衰减 + 重要度</span>
          </div>

          <label className="field" style={{ marginBottom: 10 }}>
            检索问题
            <input
              type="text"
              data-testid="input-memory-search"
              placeholder="例如：我的巡检报告偏好哪个时区？"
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
              {busyAction === "search" ? "检索中..." : "检索我的记忆"}
            </button>
          </div>

          {searchResult && (
            <div data-testid="memory-search-results">
              <div className="muted mono" style={{ fontSize: 12, marginBottom: 8 }}>
                命中 {searchResult.hits.length} 条 / 候选 {searchResult.total_candidates} 条 · 耗时 {searchResult.latency_ms.toFixed(2)}ms
              </div>
              <div className="table-scroll-hint">窄屏支持左右滑动 ↔</div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>记忆内容</th>
                      <th className="num" title="词法匹配得分 (Lexical)">词法 (Lex)</th>
                      <th className="num" title="语义向量相似度 (Vector)">向量 (Vec)</th>
                      <th className="num" title="时间衰减新鲜度得分 (Recency)">时效 (Rec)</th>
                      <th className="num" title="写入重要度权重 (Importance)">重要度 (Imp)</th>
                      <th className="num" title="加权融合综合分 (Final)">综合分 (Final)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {searchResult.hits.map((h) => (
                      <tr key={h.memory_id} data-testid={`memory-hit-${h.memory_id}`}>
                        <td>
                          <div className="mono" style={{ fontSize: 11 }}>
                            {h.memory_id} · <span className="badge info">{MEMORY_TYPE_ZH[h.memory_type] || h.memory_type}</span>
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
                          当前用户 {userId} 暂无匹配的有效记忆。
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
            用户「<span className="mono">{userId}</span>」的已存记忆（共 {memories.length} 条）
          </h3>
          <div className="btn-row">
            <label className="auth-label">
              类型筛选
              <select
                data-testid="select-memory-type-filter"
                value={typeFilter}
                onChange={(e) => setTypeFilter(e.target.value)}
              >
                <option value="all">全部类型</option>
                <option value="profile">画像偏好 (profile)</option>
                <option value="semantic">语义事实 (semantic)</option>
                <option value="episodic">会话情景 (episodic)</option>
              </select>
            </label>
            <label className="auth-label">
              状态筛选
              <select
                data-testid="select-memory-status-filter"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                <option value="all">全部状态</option>
                <option value="active">生效中 (active)</option>
                <option value="superseded">已被覆写 (superseded)</option>
                <option value="expired">已过期 (expired)</option>
              </select>
            </label>
            <button
              type="button"
              className="btn"
              onClick={() => void loadMemories(tenantId, userId, statusFilter, typeFilter)}
            >
              刷新列表
            </button>
          </div>
        </div>

        <div className="table-scroll-hint">窄屏下表格支持左右滑动查看完整列 ↔</div>
        <div className="table-wrap">
          <table data-testid="memory-table">
            <thead>
              <tr>
                <th>记忆 ID 与规范键</th>
                <th>记忆类型</th>
                <th>记忆内容</th>
                <th className="num">重要度</th>
                <th>状态</th>
                <th>更新时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {memories.map((m) => (
                <tr key={m.memory_id} data-testid={`memory-row-${m.memory_id}`}>
                  <td>
                    <div className="mono" style={{ fontSize: 12 }}>{m.memory_id}</div>
                    {m.memory_key && <div className="mono muted" style={{ fontSize: 11 }}>规范键: {m.memory_key}</div>}
                    {m.session_id && <div className="mono muted" style={{ fontSize: 11 }}>会话: {m.session_id}</div>}
                  </td>
                  <td>
                    <span className="badge info">{MEMORY_TYPE_ZH[m.memory_type] || m.memory_type}</span>
                  </td>
                  <td>
                    <div>{m.content}</div>
                    {m.superseded_by && (
                      <div className="mono muted" style={{ fontSize: 11 }}>
                        已被覆写为: {m.superseded_by}
                      </div>
                    )}
                    {m.expires_at && (
                      <div className="mono muted" style={{ fontSize: 11 }}>
                        过期时间: {m.expires_at}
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
                      {formatLifecycleZh(m.status)}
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
                      title="显式永久遗忘并从向量存储与图存储中移除"
                      disabled={busyAction !== null}
                      onClick={() => void handleForget(m.memory_id)}
                    >
                      永久遗忘 (Forget)
                    </button>
                  </td>
                </tr>
              ))}
              {memories.length === 0 && (
                <tr>
                  <td colSpan={7} className="muted">
                    用户 {userId} 在当前筛选条件下暂无已存储记忆。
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
