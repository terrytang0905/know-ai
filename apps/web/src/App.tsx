import { useEffect, useState } from "react";
import { api, decodeJwtPayload, setAuthToken } from "./api";
import { AblationDashboard } from "./components/AblationDashboard";
import { CompilerGraphExplorer } from "./components/CompilerGraphExplorer";
import { KnowledgeBaseManager } from "./components/KnowledgeBaseManager";
import { MemoryConsole } from "./components/MemoryConsole";
import { RetrievalWorkbench } from "./components/RetrievalWorkbench";
import { SkillContextConsole } from "./components/SkillContextConsole";
import { SyncConsole } from "./components/SyncConsole";
import type { AuthState, HealthzResponse } from "./types";

type TabId = "workbench" | "kbs" | "memory" | "skills" | "sync" | "compiler" | "ablation";

const DEMO_PERSONAS = [
  { id: "admin", label: "Admin (all scopes, admin+sync)" },
  { id: "executive", label: "Executive (exec-confidential, reader)" },
  { id: "security", label: "Security (security+eng, reader)" },
  { id: "engineering", label: "Engineering (eng+public, reader)" },
  { id: "support", label: "Support (support+public, reader)" },
  { id: "other-tenant", label: "Other Tenant (globex-inc, reader)" },
  { id: "custom", label: "Custom Bearer Token..." },
];

const INITIAL_AUTH: AuthState = {
  mode: "dev-header",
  devAuthEnabled: false,
  persona: "dev-header",
  token: null,
  claims: null,
};

export function App() {
  const [activeTab, setActiveTab] = useState<TabId>("workbench");
  const [health, setHealth] = useState<HealthzResponse | null>(null);
  const [auth, setAuth] = useState<AuthState>(INITIAL_AUTH);
  const [authReady, setAuthReady] = useState(false);
  const [authBusy, setAuthBusy] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);
  const [customTokenInput, setCustomTokenInput] = useState("");
  const [refreshKey, setRefreshKey] = useState(0);

  async function selectPersona(persona: string, devAuthEnabled: boolean) {
    setAuthError(null);
    if (persona === "custom") {
      setAuth((prev) => ({
        ...prev,
        mode: "jwt",
        devAuthEnabled,
        persona: "custom",
      }));
      return;
    }
    if (!devAuthEnabled) {
      setAuthError("Dev token minter is disabled on this server; paste a custom Bearer JWT.");
      return;
    }
    setAuthBusy(true);
    try {
      const res = await api.mintDevToken(persona);
      setAuthToken(res.token);
      setAuth({
        mode: "jwt",
        devAuthEnabled: true,
        persona: res.persona,
        token: res.token,
        claims: res.claims,
      });
      setRefreshKey((k) => k + 1);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : String(err));
    } finally {
      setAuthBusy(false);
    }
  }

  function applyCustomToken() {
    const trimmed = customTokenInput.trim().replace(/^Bearer\s+/i, "");
    if (!trimmed) {
      setAuthError("Please paste a valid HS256 Bearer JWT.");
      return;
    }
    setAuthError(null);
    setAuthToken(trimmed);
    const decoded = decodeJwtPayload(trimmed);
    setAuth((prev) => ({
      ...prev,
      mode: "jwt",
      persona: "custom",
      token: trimmed,
      claims: decoded,
    }));
    setRefreshKey((k) => k + 1);
  }

  async function refreshHealth() {
    try {
      const h = await api.healthz();
      setHealth(h);
      return h;
    } catch {
      setHealth(null);
      return null;
    }
  }

  useEffect(() => {
    let cancelled = false;
    async function bootstrap() {
      const h = await refreshHealth();
      if (cancelled) return;
      if (h?.auth_mode === "jwt") {
        const devEnabled = Boolean(h.dev_auth_enabled);
        if (devEnabled) {
          try {
            const res = await api.mintDevToken("admin");
            if (!cancelled) {
              setAuthToken(res.token);
              setAuth({
                mode: "jwt",
                devAuthEnabled: true,
                persona: res.persona,
                token: res.token,
                claims: res.claims,
              });
            }
          } catch (err) {
            if (!cancelled) {
              setAuthError(err instanceof Error ? err.message : String(err));
              setAuth({
                mode: "jwt",
                devAuthEnabled: true,
                persona: "custom",
                token: null,
                claims: null,
              });
            }
          }
        } else {
          setAuth({
            mode: "jwt",
            devAuthEnabled: false,
            persona: "custom",
            token: null,
            claims: null,
          });
        }
      } else {
        setAuthToken(null);
        setAuth(INITIAL_AUTH);
      }
      if (!cancelled) {
        setAuthReady(true);
      }
    }
    void bootstrap();
    return () => {
      cancelled = true;
    };
  }, []);

  const busName = health?.event_bus_backend || health?.event_bus?.backend || "offline";
  const embName = health?.engine_backends?.embedder?.backend || "offline";
  const vecName = health?.engine_backends?.vector_store?.backend || "offline";
  const graphName = health?.engine_backends?.graph_store?.backend || "offline";
  const rerankName = health?.engine_backends?.reranker?.backend || "offline";
  const genName = health?.engine_backends?.generator?.backend || "offline";
  const authModeLabel = health?.auth_mode || auth.mode;

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">KA</div>
          <div>
            <h1>Know AI Console</h1>
            <div className="subtitle">veKnow 4-Layer Enterprise Knowledge Intelligence — Debugging &amp; Evaluation</div>
          </div>
        </div>

        <div className="badge-row" data-testid="header-backend-badges">
          <span className={`badge ${health?.status === "ok" ? "ok" : "err"}`}>
            gateway: {health?.status || "unreachable"}
          </span>
          <span className={`badge ${authModeLabel === "jwt" ? "ok" : "warn"}`} data-testid="badge-auth-mode">
            auth: {authModeLabel}
          </span>
          <span className="badge info">bus: {busName}</span>
          <span className="badge info" data-testid="badge-embedder">embedder: {embName}</span>
          <span className="badge info">vector: {vecName}</span>
          <span className="badge info">graph: {graphName}</span>
          <span className="badge purple">reranker: {rerankName}</span>
          <span className="badge purple" data-testid="badge-generator">generator: {genName}</span>
        </div>
      </header>

      {auth.mode === "jwt" && (
        <div className="auth-bar" data-testid="jwt-auth-bar">
          <div className="auth-bar-controls">
            <label className="auth-label">
              JWT Persona
              <select
                data-testid="select-auth-persona"
                value={auth.persona}
                disabled={authBusy}
                onChange={(e) => void selectPersona(e.target.value, auth.devAuthEnabled)}
              >
                {DEMO_PERSONAS.filter((p) => auth.devAuthEnabled || p.id === "custom").map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label}
                  </option>
                ))}
              </select>
            </label>

            {(auth.persona === "custom" || !auth.devAuthEnabled) && (
              <div className="btn-row">
                <input
                  type="text"
                  data-testid="input-custom-token"
                  value={customTokenInput}
                  onChange={(e) => setCustomTokenInput(e.target.value)}
                  placeholder="Paste Bearer JWT..."
                  style={{ width: 280 }}
                />
                <button
                  type="button"
                  className="btn primary"
                  data-testid="btn-apply-custom-token"
                  onClick={applyCustomToken}
                >
                  Apply Token
                </button>
              </div>
            )}
          </div>

          <div className="badge-row" data-testid="active-jwt-claims">
            {auth.claims ? (
              <>
                <span className="badge ok" data-testid="badge-jwt-sub">user: {auth.claims.sub || "—"}</span>
                <span className="badge ok">tenant: {auth.claims.tenant_id || "—"}</span>
                <span className="badge purple">roles: {(auth.claims.roles || []).join(", ") || "none"}</span>
                <span className="badge info">scopes: {(auth.claims.acl_scopes || []).join(", ") || "none"}</span>
              </>
            ) : (
              <span className="badge warn">No active JWT token</span>
            )}
          </div>

          {authError && (
            <div className="alert err" style={{ marginTop: 8, marginBottom: 0, width: "100%" }}>
              {authError}
            </div>
          )}
        </div>
      )}

      <nav className="nav-tabs" aria-label="Console views">
        <button
          type="button"
          className={`nav-tab ${activeTab === "workbench" ? "active" : ""}`}
          data-testid="tab-workbench"
          onClick={() => setActiveTab("workbench")}
        >
          1. Retrieval &amp; Grounding
        </button>
        <button
          type="button"
          className={`nav-tab ${activeTab === "sync" ? "active" : ""}`}
          data-testid="tab-sync"
          onClick={() => setActiveTab("sync")}
        >
          2. Sync &amp; Reconcile
        </button>
        <button
          type="button"
          className={`nav-tab ${activeTab === "compiler" ? "active" : ""}`}
          data-testid="tab-compiler"
          onClick={() => setActiveTab("compiler")}
        >
          3. Compiler &amp; Ontology Graph
        </button>
        <button
          type="button"
          className={`nav-tab ${activeTab === "ablation" ? "active" : ""}`}
          data-testid="tab-ablation"
          onClick={() => setActiveTab("ablation")}
        >
          4. Golden Dataset Ablation
        </button>
        <button
          type="button"
          className={`nav-tab ${activeTab === "kbs" ? "active" : ""}`}
          data-testid="tab-kbs"
          onClick={() => setActiveTab("kbs")}
        >
          5. Knowledge Bases
        </button>
        <button
          type="button"
          className={`nav-tab ${activeTab === "memory" ? "active" : ""}`}
          data-testid="tab-memory"
          onClick={() => setActiveTab("memory")}
        >
          6. Memory
        </button>
        <button
          type="button"
          className={`nav-tab ${activeTab === "skills" ? "active" : ""}`}
          data-testid="tab-skills-context"
          onClick={() => setActiveTab("skills")}
        >
          7. Skills &amp; Context
        </button>
      </nav>

      <main className="main-content">
        {!authReady ? (
          <div className="card">
            <div className="muted">Initializing Know AI session...</div>
          </div>
        ) : (
          <>
            {activeTab === "workbench" && (
              <RetrievalWorkbench
                auth={auth}
                refreshKey={refreshKey}
                onQueryComplete={() => {
                  void refreshHealth();
                  setRefreshKey((k) => k + 1);
                }}
              />
            )}
            {activeTab === "kbs" && (
              <KnowledgeBaseManager
                auth={auth}
                refreshKey={refreshKey}
                onMutated={() => {
                  void refreshHealth();
                  setRefreshKey((k) => k + 1);
                }}
              />
            )}
            {activeTab === "memory" && (
              <MemoryConsole
                auth={auth}
                refreshKey={refreshKey}
                onMutated={() => {
                  void refreshHealth();
                  setRefreshKey((k) => k + 1);
                }}
              />
            )}
            {activeTab === "skills" && (
              <SkillContextConsole
                auth={auth}
                refreshKey={refreshKey}
                onMutated={() => {
                  void refreshHealth();
                  setRefreshKey((k) => k + 1);
                }}
              />
            )}
            {activeTab === "sync" && (
              <SyncConsole
                health={health}
                auth={auth}
                onMutated={() => {
                  void refreshHealth();
                  setRefreshKey((k) => k + 1);
                }}
              />
            )}
            {activeTab === "compiler" && (
              <CompilerGraphExplorer auth={auth} refreshKey={refreshKey} />
            )}
            {activeTab === "ablation" && <AblationDashboard />}
          </>
        )}
      </main>
    </div>
  );
}
