import { useEffect, useState } from "react";
import { api, decodeJwtPayload, setAuthToken } from "./api";
import { AblationDashboard } from "./components/AblationDashboard";
import { CompilerGraphExplorer } from "./components/CompilerGraphExplorer";
import { KnowledgeBaseManager } from "./components/KnowledgeBaseManager";
import { MemoryConsole } from "./components/MemoryConsole";
import { RetrievalWorkbench } from "./components/RetrievalWorkbench";
import { SkillContextConsole } from "./components/SkillContextConsole";
import { SyncConsole } from "./components/SyncConsole";
import {
  APP_SUBTITLE_ZH,
  APP_TITLE_ZH,
  DEMO_PERSONAS_ZH,
  NAV_TABS_ZH,
  buildBackendBadges,
} from "./i18n.zh";
import type { AuthState, HealthzResponse } from "./types";

type TabId = "workbench" | "kbs" | "memory" | "skills" | "sync" | "compiler" | "ablation";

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
      setAuthError("当前服务端已关闭开发令牌签发接口，请粘贴自定义 Bearer JWT。");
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
      setAuthError("请粘贴有效的 HS256 Bearer JWT 令牌。");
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

  const headerBadges = buildBackendBadges(health, null, auth.mode, true);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">KA</div>
          <div>
            <h1>{APP_TITLE_ZH}</h1>
            <div className="subtitle">{APP_SUBTITLE_ZH}</div>
          </div>
        </div>

        <div className="badge-row" data-testid="header-backend-badges">
          {headerBadges.map((b) => (
            <span
              key={b.key}
              className={`badge ${b.tone}`}
              data-testid={b.testId}
              title={b.tooltip}
            >
              {b.label}: {b.value}
            </span>
          ))}
        </div>
      </header>

      {auth.mode === "jwt" && (
        <div className="auth-bar" data-testid="jwt-auth-bar">
          <div className="auth-bar-controls">
            <label className="auth-label">
              {auth.devAuthEnabled ? "JWT 演示身份（服务端强校验）" : "JWT 身份认证（已关闭免密签发）"}
              <select
                data-testid="select-auth-persona"
                value={auth.persona}
                disabled={authBusy}
                onChange={(e) => void selectPersona(e.target.value, auth.devAuthEnabled)}
              >
                {DEMO_PERSONAS_ZH.filter((p) => auth.devAuthEnabled || p.id === "custom").map((p) => (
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
                  placeholder="粘贴 Bearer JWT 令牌..."
                  style={{ width: 280, maxWidth: "100%" }}
                />
                <button
                  type="button"
                  className="btn primary"
                  data-testid="btn-apply-custom-token"
                  onClick={applyCustomToken}
                >
                  应用令牌
                </button>
              </div>
            )}
          </div>

          <div className="badge-row" data-testid="active-jwt-claims">
            {auth.claims ? (
              <>
                <span className="badge ok" data-testid="badge-jwt-sub" title="当前 JWT 主体用户 (sub)，用于分层记忆隔离">
                  用户: {auth.claims.sub || "—"}
                </span>
                <span className="badge ok" title="当前 JWT 所属租户 (tenant_id)">
                  租户: {auth.claims.tenant_id || "—"}
                </span>
                <span className="badge purple" title="RBAC 角色（写操作需 admin 或 sync 角色）">
                  角色: {(auth.claims.roles || []).join(", ") || "无"}
                </span>
                <span className="badge info" title="当前身份具备的 ACL 权限范围">
                  ACL 权限 ({(auth.claims.acl_scopes || []).length}): {(auth.claims.acl_scopes || []).join(", ") || "无"}
                </span>
              </>
            ) : (
              <span className="badge warn">
                {auth.devAuthEnabled ? "当前未加载有效 JWT 令牌" : "已关闭免密开发令牌 · 请粘贴 Bearer JWT 登录"}
              </span>
            )}
          </div>

          {!auth.devAuthEnabled && !auth.token && (
            <div
              className="alert warn"
              data-testid="dev-auth-disabled-hint"
              style={{ marginTop: 8, marginBottom: 0, width: "100%" }}
            >
              当前服务端已关闭免密 <code>dev-token</code> 签发接口。请通过运维脚本（如{" "}
              <code>python3 scripts/mint_jwt.py --persona admin</code>）或认证中心获取 Bearer JWT，粘贴至上方输入框并点击「应用令牌」后即可访问控制台。
            </div>
          )}

          {authError && (
            <div className="alert err" style={{ marginTop: 8, marginBottom: 0, width: "100%" }}>
              {authError}
            </div>
          )}
        </div>
      )}

      <nav className="nav-tabs" aria-label="控制台主导航">
        <button
          type="button"
          className={`nav-tab ${activeTab === "workbench" ? "active" : ""}`}
          data-testid="tab-workbench"
          onClick={() => setActiveTab("workbench")}
        >
          {NAV_TABS_ZH.workbench}
        </button>
        <button
          type="button"
          className={`nav-tab ${activeTab === "sync" ? "active" : ""}`}
          data-testid="tab-sync"
          onClick={() => setActiveTab("sync")}
        >
          {NAV_TABS_ZH.sync}
        </button>
        <button
          type="button"
          className={`nav-tab ${activeTab === "compiler" ? "active" : ""}`}
          data-testid="tab-compiler"
          onClick={() => setActiveTab("compiler")}
        >
          {NAV_TABS_ZH.compiler}
        </button>
        <button
          type="button"
          className={`nav-tab ${activeTab === "ablation" ? "active" : ""}`}
          data-testid="tab-ablation"
          onClick={() => setActiveTab("ablation")}
        >
          {NAV_TABS_ZH.ablation}
        </button>
        <button
          type="button"
          className={`nav-tab ${activeTab === "kbs" ? "active" : ""}`}
          data-testid="tab-kbs"
          onClick={() => setActiveTab("kbs")}
        >
          {NAV_TABS_ZH.kbs}
        </button>
        <button
          type="button"
          className={`nav-tab ${activeTab === "memory" ? "active" : ""}`}
          data-testid="tab-memory"
          onClick={() => setActiveTab("memory")}
        >
          {NAV_TABS_ZH.memory}
        </button>
        <button
          type="button"
          className={`nav-tab ${activeTab === "skills" ? "active" : ""}`}
          data-testid="tab-skills-context"
          onClick={() => setActiveTab("skills")}
        >
          {NAV_TABS_ZH.skills}
        </button>
      </nav>

      <main className="main-content">
        {!authReady ? (
          <div className="card">
            <div className="muted">正在初始化 Know AI 会话与后端健康状态...</div>
          </div>
        ) : auth.mode === "jwt" && !auth.token ? (
          <div className="card" data-testid="jwt-login-gate">
            <h2>请粘贴 Bearer JWT 令牌以进入控制台</h2>
            <p className="muted">
              当前环境已启用 JWT 强校验并关闭免密 <code>/v1/auth/dev-token</code> 签发接口。请使用{" "}
              <code>python3 scripts/mint_jwt.py --persona admin</code> 签发令牌后粘贴到顶部认证栏并点击「应用令牌」。
            </p>
          </div>
        ) : (
          <>
            {activeTab === "workbench" && (
              <RetrievalWorkbench
                auth={auth}
                health={health}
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
              <CompilerGraphExplorer auth={auth} health={health} refreshKey={refreshKey} />
            )}
            {activeTab === "ablation" && <AblationDashboard />}
          </>
        )}
      </main>
    </div>
  );
}
