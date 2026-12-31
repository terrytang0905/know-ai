import { type ChangeEvent, useEffect, useState } from "react";
import { api } from "../api";
import type {
  AuthState,
  ContextBundleResponse,
  KnowledgeBase,
  SkillRouteResponse,
  SkillSpec,
} from "../types";

const SAMPLE_HSM_SKILL_MD = `---
skill_id: hsm-incident-triage
name: HSM Incident Triage
description: Structured incident triage checklist for HSMCluster quorum and TokenVault key ceremonies.
version: 1.0.0
triggers:
  - hsm quorum
  - hardware security module
  - 硬件安全模块
tags: [hsm, security, sre]
acl_scopes: [engineering, security]
---
## HSM Incident Triage Checklist
1. Verify OrderGateway -> TokenVault -> HSMCluster dependency chain.
2. Page 3-of-5 dual-custody quorum officers before initiating master key recovery.
3. Never record raw key shares or plaintext tokens in incident timelines.`;

const SAMPLE_EXEC_SKILL_MD = `---
skill_id: ma-deal-review
name: Executive M&A Deal Review
description: Confidential board briefing rubric for Project Horizon valuation and antitrust clearance.
version: 1.0.0
triggers:
  - project horizon
  - m&a deal review
tags: [executive, ma, confidential]
acl_scopes: [exec-confidential, legal-restricted]
---
## Executive M&A Review Protocol
1. Validate board-approved valuation envelope and earn-out milestones.
2. Surface antitrust and regulatory clearance dependencies.
3. Restrict distribution to exec-confidential principals.`;

export function SkillContextConsole({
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
  const jwtScopes = auth.claims?.acl_scopes || [];
  const jwtRoles = auth.claims?.roles || [];
  const canWrite = !isJwtMode || jwtRoles.includes("admin") || jwtRoles.includes("sync");

  const [devTenantId, setDevTenantId] = useState("acme-corp");
  const [devUserId, setDevUserId] = useState("dev-user");
  const [devScopes, setDevScopes] = useState("engineering, public");

  const tenantId = isJwtMode && jwtTenant ? jwtTenant : devTenantId;
  const userId = isJwtMode && jwtSub ? jwtSub : devUserId;
  const activeScopes = isJwtMode
    ? jwtScopes
    : devScopes
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);

  // Skill registry state
  const [skills, setSkills] = useState<SkillSpec[]>([]);
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [skillMarkdown, setSkillMarkdown] = useState(SAMPLE_HSM_SKILL_MD);

  // Intent router tester state
  const [routeQuery, setRouteQuery] = useState("How should we triage an HSM quorum alert?");
  const [routeResult, setRouteResult] = useState<SkillRouteResponse | null>(null);

  // Unified Context Assembler state
  const [asmQuery, setAsmQuery] = useState(
    "What HSM quorum requirement applies to OrderGateway and how should we triage an HSM quorum incident?",
  );
  const [asmKbId, setAsmKbId] = useState("");
  const [tokenBudget, setTokenBudget] = useState("1200");
  const [includeKnowledge, setIncludeKnowledge] = useState(true);
  const [includeMemory, setIncludeMemory] = useState(true);
  const [includeSkills, setIncludeSkills] = useState(true);
  const [bundle, setBundle] = useState<ContextBundleResponse | null>(null);

  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  async function loadSkillsAndKbs() {
    if (!tenantId) return;
    try {
      const [skRes, kbRes] = await Promise.all([
        api.listSkills(tenantId),
        api.listKBs(tenantId),
      ]);
      setSkills(skRes.skills || []);
      setKbs(kbRes.knowledge_bases || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  useEffect(() => {
    setError(null);
    setRouteResult(null);
    setBundle(null);
    void loadSkillsAndKbs();
  }, [tenantId, auth.token, refreshKey]);

  function handleSkillFilePick(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") setSkillMarkdown(reader.result);
    };
    reader.readAsText(file);
  }

  async function handleRegisterSkill() {
    if (!skillMarkdown.trim()) {
      setError("Please paste or load a SKILL.md document.");
      return;
    }
    setBusyAction("register");
    setError(null);
    setNotice(null);
    try {
      const res = await api.registerSkill(tenantId, { skill_markdown: skillMarkdown });
      if (res.deduplicated) {
        setNotice(`Skill "${res.skill.skill_id}" unchanged (deduplicated, 0 duplicate writes).`);
      } else {
        setNotice(`Registered skill "${res.skill.skill_id}" (${res.skill.name} v${res.skill.version}, status=${res.status}).`);
      }
      await loadSkillsAndKbs();
      onMutated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleDeleteSkill(skillId: string) {
    setBusyAction(`del-${skillId}`);
    setError(null);
    setNotice(null);
    try {
      await api.deleteSkill(tenantId, skillId);
      setNotice(`Deleted skill "${skillId}" from Milvus & Neo4j.`);
      await loadSkillsAndKbs();
      onMutated?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleRouteSkills() {
    if (!routeQuery.trim()) return;
    setBusyAction("route");
    setError(null);
    try {
      const res = await api.routeSkills(tenantId, {
        query: routeQuery.trim(),
        acl_scopes: activeScopes,
        top_k: 3,
      });
      setRouteResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleAssembleContext() {
    if (!asmQuery.trim()) return;
    setBusyAction("assemble");
    setError(null);
    try {
      const parsedBudget = Number.parseInt(tokenBudget, 10);
      const res = await api.assembleContext(tenantId, userId, {
        query: asmQuery.trim(),
        acl_scopes: activeScopes,
        kb_ids: asmKbId ? [asmKbId] : undefined,
        token_budget: Number.isFinite(parsedBudget) ? parsedBudget : 1200,
        include_knowledge: includeKnowledge,
        include_memory: includeMemory,
        include_skills: includeSkills,
      });
      setBundle(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function copyCompiledContext() {
    if (!bundle?.compiled_prompt_context) return;
    try {
      await navigator.clipboard.writeText(bundle.compiled_prompt_context);
      setNotice("Copied compiled_prompt_context to clipboard.");
    } catch {
      setNotice("Compiled context is selected below (clipboard API unavailable in headless mode).");
    }
  }

  const budgetDenom = bundle ? Math.max(1, bundle.token_budget) : 1;

  return (
    <div data-testid="view-skills-context">
      {!canWrite && (
        <div className="alert warn" data-testid="skill-rbac-notice">
          <strong>Read-only JWT Persona ({auth.persona}):</strong> Registering/deleting Skills requires{" "}
          <span className="mono">admin</span> or <span className="mono">sync</span> role. Skill routing and{" "}
          <span className="mono">/v1/context/assemble</span> remain available under your verified ACL scopes.
        </div>
      )}

      {error && (
        <div className="alert err" data-testid="skill-error">
          {error}
        </div>
      )}
      {notice && (
        <div className="alert ok" data-testid="skill-notice">
          {notice}
        </div>
      )}

      {!isJwtMode && (
        <div className="card">
          <div className="form-grid-3">
            <label className="field">
              Tenant ID
              <input type="text" value={devTenantId} onChange={(e) => setDevTenantId(e.target.value)} />
            </label>
            <label className="field">
              User ID
              <input type="text" value={devUserId} onChange={(e) => setDevUserId(e.target.value)} />
            </label>
            <label className="field">
              ACL Scopes
              <input type="text" value={devScopes} onChange={(e) => setDevScopes(e.target.value)} />
            </label>
          </div>
        </div>
      )}

      {/* Unified Context Assembler Workbench */}
      <div className="card" data-testid="context-assembler-card">
        <div className="card-header">
          <h2>Unified Agent Context Assembler (/v1/context/assemble)</h2>
          <span className="badge ok">Knowledge + Memory + Skills · Token Budget Enforced</span>
        </div>

        <label className="field" style={{ marginBottom: 10 }}>
          Agent Task / User Query
          <textarea
            data-testid="input-assemble-query"
            value={asmQuery}
            onChange={(e) => setAsmQuery(e.target.value)}
          />
        </label>

        <div className="form-grid-3">
          <label className="field">
            Token Budget
            <input
              type="text"
              data-testid="input-token-budget"
              value={tokenBudget}
              onChange={(e) => setTokenBudget(e.target.value)}
            />
          </label>
          <label className="field">
            Knowledge Base Scope
            <select
              data-testid="select-assemble-kb"
              value={asmKbId}
              onChange={(e) => setAsmKbId(e.target.value)}
            >
              <option value="">All Knowledge Bases</option>
              {kbs.map((kb) => (
                <option key={kb.kb_id} value={kb.kb_id}>
                  {kb.name} ({kb.kb_id})
                </option>
              ))}
            </select>
          </label>
          <div className="toggle-row" style={{ margin: 0, alignItems: "center" }}>
            <label className="toggle-item">
              <input
                type="checkbox"
                checked={includeKnowledge}
                onChange={(e) => setIncludeKnowledge(e.target.checked)}
              />
              Knowledge
            </label>
            <label className="toggle-item">
              <input
                type="checkbox"
                checked={includeMemory}
                onChange={(e) => setIncludeMemory(e.target.checked)}
              />
              Memory
            </label>
            <label className="toggle-item">
              <input
                type="checkbox"
                checked={includeSkills}
                onChange={(e) => setIncludeSkills(e.target.checked)}
              />
              Skills
            </label>
          </div>
        </div>

        <div className="btn-row" style={{ marginTop: 10 }}>
          <button
            type="button"
            className="btn primary"
            data-testid="btn-assemble-context"
            disabled={busyAction !== null}
            onClick={() => void handleAssembleContext()}
          >
            {busyAction === "assemble" ? "Assembling Context..." : "Assemble Unified Context"}
          </button>
          {bundle && (
            <button type="button" className="btn" onClick={() => void copyCompiledContext()}>
              Copy Compiled Context
            </button>
          )}
        </div>

        {bundle && (
          <div style={{ marginTop: 16 }} data-testid="context-bundle-result">
            <div className="card-header" style={{ marginBottom: 8 }}>
              <h3>
                Token Budget Usage: <span className="mono" data-testid="token-usage-summary">{bundle.token_usage.total} / {bundle.token_budget}</span>
              </h3>
              <div className="badge-row">
                <span className={`badge ${bundle.token_usage.total <= bundle.token_budget ? "ok" : "err"}`}>
                  {bundle.token_usage.truncated ? "TRUNCATED TO BUDGET" : "WITHIN BUDGET"}
                </span>
                <span className="badge info">knowledge: {bundle.latency_breakdown.knowledge_ms.toFixed(1)}ms</span>
                <span className="badge purple">memory: {bundle.latency_breakdown.memory_ms.toFixed(1)}ms</span>
                <span className="badge ok">skills: {bundle.latency_breakdown.skill_ms.toFixed(1)}ms</span>
                <span className="badge">
                  gateway: {(bundle.latency_breakdown.gateway_ms ?? bundle.latency_breakdown.total_ms).toFixed(1)}ms
                </span>
              </div>
            </div>

            <div className="latency-bar" data-testid="token-budget-bar" aria-label="Token budget usage bar">
              <div
                title={`Knowledge: ${bundle.token_usage.knowledge} tokens`}
                style={{ width: `${Math.min(100, (bundle.token_usage.knowledge / budgetDenom) * 100)}%`, background: "#38bdf8" }}
              />
              <div
                title={`Memory: ${bundle.token_usage.memory} tokens`}
                style={{ width: `${Math.min(100, (bundle.token_usage.memory / budgetDenom) * 100)}%`, background: "#a78bfa" }}
              />
              <div
                title={`Skills: ${bundle.token_usage.skills} tokens`}
                style={{ width: `${Math.min(100, (bundle.token_usage.skills / budgetDenom) * 100)}%`, background: "#22c55e" }}
              />
            </div>
            <div className="latency-legend" style={{ marginBottom: 14 }}>
              <span><span className="legend-dot" style={{ background: "#38bdf8" }} />Knowledge: {bundle.token_usage.knowledge} tok</span>
              <span><span className="legend-dot" style={{ background: "#a78bfa" }} />Memory: {bundle.token_usage.memory} tok ({bundle.memories.length} hits)</span>
              <span><span className="legend-dot" style={{ background: "#22c55e" }} />Skills: {bundle.token_usage.skills} tok ({bundle.skills.matched_skills.length} matched)</span>
            </div>

            <div className="grid-2">
              <div>
                <h3 style={{ marginBottom: 6 }}>Pillar Summary</h3>
                <div className="alert ok" style={{ marginBottom: 8 }}>
                  <strong>Knowledge:</strong>{" "}
                  {bundle.knowledge.abstained
                    ? `Abstained (${bundle.knowledge.abstention_reason})`
                    : `${bundle.knowledge.citations.length} citations (${bundle.knowledge.generation_mode})`}
                </div>
                <div className="alert ok" style={{ marginBottom: 8 }}>
                  <strong>Memory ({bundle.user_id}):</strong>{" "}
                  {bundle.memories.length > 0
                    ? bundle.memories.map((m) => `${m.memory_type}:${m.memory_key || m.memory_id}`).join(", ")
                    : "No matching active memories"}
                </div>
                <div className="alert ok" style={{ marginBottom: 0 }}>
                  <strong>Skills:</strong>{" "}
                  {bundle.skills.abstained
                    ? `Abstained (${bundle.skills.abstention_reason})`
                    : bundle.skills.matched_skills.map((s) => `${s.skill_id}@${s.version}`).join(", ")}
                </div>
              </div>

              <div>
                <h3 style={{ marginBottom: 6 }}>Compiled Prompt Context (Ready for Agent / MCP)</h3>
                <pre className="log-pre" data-testid="compiled-prompt-context" style={{ maxHeight: 240 }}>
                  {bundle.compiled_prompt_context || "(empty context bundle)"}
                </pre>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Skill Registry + Intent Router */}
      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h2>Register SKILL.md Package</h2>
            <div className="btn-row">
              <button
                type="button"
                className="btn"
                data-testid="btn-load-sample-hsm"
                onClick={() => setSkillMarkdown(SAMPLE_HSM_SKILL_MD)}
              >
                Load HSM Sample
              </button>
              <button
                type="button"
                className="btn"
                data-testid="btn-load-sample-exec"
                onClick={() => setSkillMarkdown(SAMPLE_EXEC_SKILL_MD)}
              >
                Load Exec Sample
              </button>
            </div>
          </div>

          <label className="field" style={{ marginBottom: 8 }}>
            Upload SKILL.md File (optional)
            <input type="file" accept=".md,.markdown" onChange={handleSkillFilePick} disabled={!canWrite} />
          </label>

          <label className="field" style={{ marginBottom: 10 }}>
            SKILL.md Content (YAML Frontmatter + Markdown Instructions — data-only, never executed)
            <textarea
              data-testid="input-skill-markdown"
              style={{ minHeight: 170, fontFamily: "var(--mono)", fontSize: 12 }}
              value={skillMarkdown}
              onChange={(e) => setSkillMarkdown(e.target.value)}
              disabled={!canWrite}
            />
          </label>

          <button
            type="button"
            className="btn primary"
            data-testid="btn-register-skill"
            disabled={!canWrite || busyAction !== null}
            onClick={() => void handleRegisterSkill()}
          >
            {busyAction === "register" ? "Registering..." : "Register SKILL.md"}
          </button>
        </div>

        <div className="card">
          <div className="card-header">
            <h2>ACL-Filtered Skill Intent Router</h2>
            <span className="badge purple">Trigger + Lexical + Vector + Abstention</span>
          </div>

          <label className="field" style={{ marginBottom: 10 }}>
            Test Routing Query
            <input
              type="text"
              data-testid="input-route-query"
              value={routeQuery}
              onChange={(e) => setRouteQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") void handleRouteSkills();
              }}
            />
          </label>

          <div className="btn-row" style={{ marginBottom: 12 }}>
            <button
              type="button"
              className="btn primary"
              data-testid="btn-route-skills"
              disabled={busyAction !== null}
              onClick={() => void handleRouteSkills()}
            >
              {busyAction === "route" ? "Routing..." : "Test Skill Route"}
            </button>
          </div>

          {routeResult && (
            <div data-testid="skill-route-results">
              <div className="badge-row" style={{ marginBottom: 10 }}>
                {routeResult.abstained ? (
                  <span className="badge warn" data-testid="skill-route-abstained">
                    ABSTAINED: {routeResult.abstention_reason}
                  </span>
                ) : (
                  <span className="badge ok" data-testid="skill-route-matched">
                    MATCHED ({routeResult.matched_skills.length})
                  </span>
                )}
                <span className="badge info">{routeResult.latency_ms.toFixed(2)}ms</span>
              </div>

              {routeResult.matched_skills.map((hit) => (
                <div key={hit.skill_id} className="kb-card" style={{ marginBottom: 8, cursor: "default" }}>
                  <div className="card-header" style={{ marginBottom: 4 }}>
                    <strong>
                      {hit.name} <span className="mono muted">({hit.skill_id}@{hit.version})</span>
                    </strong>
                    <span className="badge ok">score: {hit.final_score.toFixed(3)}</span>
                  </div>
                  <div className="mono muted" style={{ fontSize: 11, marginBottom: 4 }}>
                    trig={hit.trigger_score.toFixed(2)} · lex={hit.lexical_score.toFixed(2)} · vec={hit.vector_score.toFixed(2)}
                    {hit.matched_triggers.length > 0 ? ` · matched=[${hit.matched_triggers.join(", ")}]` : ""}
                  </div>
                  <div style={{ fontSize: 12 }}>{hit.description}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Registered Skills Table */}
      <div className="card">
        <div className="card-header">
          <h3>Registered Skills ({skills.length})</h3>
          <button type="button" className="btn" onClick={() => void loadSkillsAndKbs()}>
            Refresh
          </button>
        </div>

        <div className="table-wrap">
          <table data-testid="skills-table">
            <thead>
              <tr>
                <th>Skill ID &amp; Name</th>
                <th>Version</th>
                <th>Triggers</th>
                <th>ACL Scopes</th>
                <th>Status</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {skills.map((sk) => (
                <tr key={sk.skill_id} data-testid={`skill-row-${sk.skill_id}`}>
                  <td>
                    <div className="mono">{sk.skill_id}</div>
                    <div className="muted" style={{ fontSize: 12 }}>{sk.name}</div>
                  </td>
                  <td className="mono">{sk.version}</td>
                  <td className="mono" style={{ fontSize: 11 }}>
                    {sk.triggers.slice(0, 3).join(", ") || "—"}
                  </td>
                  <td className="mono" style={{ fontSize: 12 }}>
                    {sk.acl_scopes.join(", ")}
                  </td>
                  <td>
                    <span className={`badge ${sk.status === "active" ? "ok" : "err"}`}>
                      {sk.status}
                    </span>
                  </td>
                  <td>
                    <button
                      type="button"
                      className="btn danger"
                      data-testid={`btn-delete-skill-${sk.skill_id}`}
                      disabled={!canWrite || busyAction !== null}
                      onClick={() => void handleDeleteSkill(sk.skill_id)}
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
              {skills.length === 0 && (
                <tr>
                  <td colSpan={6} className="muted">
                    No authorized skills registered yet for tenant {tenantId}.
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
