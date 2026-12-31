import { useEffect, useState } from "react";
import { api } from "./api";
import { AblationDashboard } from "./components/AblationDashboard";
import { CompilerGraphExplorer } from "./components/CompilerGraphExplorer";
import { RetrievalWorkbench } from "./components/RetrievalWorkbench";
import { SyncConsole } from "./components/SyncConsole";
import type { HealthzResponse } from "./types";

type TabId = "workbench" | "sync" | "compiler" | "ablation";

export function App() {
  const [activeTab, setActiveTab] = useState<TabId>("workbench");
  const [health, setHealth] = useState<HealthzResponse | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  async function refreshHealth() {
    try {
      const h = await api.healthz();
      setHealth(h);
    } catch {
      setHealth(null);
    }
  }

  useEffect(() => {
    void refreshHealth();
  }, []);

  const busName = health?.event_bus_backend || health?.event_bus?.backend || "offline";
  const vecName = health?.engine_backends?.vector_store?.backend || "offline";
  const graphName = health?.engine_backends?.graph_store?.backend || "offline";
  const rerankName = health?.engine_backends?.reranker?.backend || "offline";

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
          <span className="badge info">bus: {busName}</span>
          <span className="badge info">vector: {vecName}</span>
          <span className="badge info">graph: {graphName}</span>
          <span className="badge purple">reranker: {rerankName}</span>
        </div>
      </header>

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
      </nav>

      <main className="main-content">
        {activeTab === "workbench" && (
          <RetrievalWorkbench
            onQueryComplete={() => {
              void refreshHealth();
              setRefreshKey((k) => k + 1);
            }}
          />
        )}
        {activeTab === "sync" && (
          <SyncConsole
            health={health}
            onMutated={() => {
              void refreshHealth();
              setRefreshKey((k) => k + 1);
            }}
          />
        )}
        {activeTab === "compiler" && <CompilerGraphExplorer refreshKey={refreshKey} />}
        {activeTab === "ablation" && <AblationDashboard />}
      </main>
    </div>
  );
}
