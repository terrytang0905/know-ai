import { type ChangeEvent, useEffect, useState } from "react";
import { api } from "../api";
import {
  GENERATION_MODE_ZH,
  MEMORY_TYPE_ZH,
  formatAbstentionReasonZh,
  formatLifecycleZh,
} from "../i18n.zh";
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

  // 技能注册表状态
  const [skills, setSkills] = useState<SkillSpec[]>([]);
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [skillMarkdown, setSkillMarkdown] = useState(SAMPLE_HSM_SKILL_MD);

  // 意图路由调试状态
  const [routeQuery, setRouteQuery] = useState("How should we triage an HSM quorum alert?");
  const [routeResult, setRouteResult] = useState<SkillRouteResponse | null>(null);

  // 统一上下文装配状态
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
      setError("请粘贴或选择一份 SKILL.md 技能定义文档。");
      return;
    }
    setBusyAction("register");
    setError(null);
    setNotice(null);
    try {
      const res = await api.registerSkill(tenantId, { skill_markdown: skillMarkdown });
      if (res.deduplicated) {
        setNotice(`技能「${res.skill.skill_id}」内容未变化（幂等去重，0 次重复写入）。`);
      } else {
        setNotice(`已注册技能「${res.skill.skill_id}」（${res.skill.name} v${res.skill.version}，状态=${res.status}）。`);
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
      setNotice(`已从向量存储与图存储中删除技能「${skillId}」。`);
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
      setNotice("已将编译后的提示词上下文复制到剪贴板。");
    } catch {
      setNotice("当前无头环境不支持剪贴板 API，请直接复制下方编译结果。");
    }
  }

  const budgetDenom = bundle ? Math.max(1, bundle.token_budget) : 1;
  const tokenOverhead = bundle
    ? Math.max(
        0,
        bundle.token_usage.total -
          bundle.token_usage.knowledge -
          bundle.token_usage.memory -
          bundle.token_usage.skills,
      )
    : 0;

  // 按实际结果区分三支柱状态样式：命中 → alert ok；拒答 → alert warn；空命中/禁用 → 中性 alert
  const knowledgeAlertClass = !bundle
    ? "alert"
    : !bundle.knowledge.enabled
      ? "alert"
      : bundle.knowledge.abstained
        ? "alert warn"
        : "alert ok";

  const memoryAlertClass = !bundle
    ? "alert"
    : bundle.memories.length > 0
      ? "alert ok"
      : "alert";

  const skillsAlertClass = !bundle
    ? "alert"
    : !bundle.skills.enabled
      ? "alert"
      : bundle.skills.abstained
        ? "alert warn"
        : bundle.skills.matched_skills.length > 0
          ? "alert ok"
          : "alert";

  return (
    <div data-testid="view-skills-context">
      {!canWrite && (
        <div className="alert warn" data-testid="skill-rbac-notice">
          <strong>只读 JWT 身份（{auth.persona}）：</strong>注册/删除技能需要{" "}
          <span className="mono">admin</span> 或 <span className="mono">sync</span> 角色；技能意图路由与统一上下文装配（
          <span className="mono">/v1/context/assemble</span>）仍可在当前已验证的 ACL 权限范围内正常使用。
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
              租户 ID
              <input type="text" value={devTenantId} onChange={(e) => setDevTenantId(e.target.value)} />
            </label>
            <label className="field">
              用户 ID
              <input type="text" value={devUserId} onChange={(e) => setDevUserId(e.target.value)} />
            </label>
            <label className="field">
              ACL 权限范围
              <input type="text" value={devScopes} onChange={(e) => setDevScopes(e.target.value)} />
            </label>
          </div>
        </div>
      )}

      {/* 统一 Agent 上下文装配台 */}
      <div className="card" data-testid="context-assembler-card">
        <div className="card-header">
          <h2>统一 Agent 上下文装配台（/v1/context/assemble）</h2>
          <span className="badge ok">知识库 + 分层记忆 + 技能路由 · Token 预算强约束</span>
        </div>

        <div className="info-strip">
          单次调用并发聚合<strong>企业知识库（溯源答案与引用）</strong>、<strong>用户隔离分层记忆</strong>与
          <strong>ACL 技能指令</strong>，严格按 Token 预算截断裁剪（默认在已命中支柱间按 知识 50% / 记忆 25% / 技能 25% 动态分配），输出可直接注入 Agent 系统提示词的结构化上下文。
        </div>

        <label className="field" style={{ marginBottom: 10 }}>
          Agent 任务描述 / 用户查询
          <textarea
            data-testid="input-assemble-query"
            value={asmQuery}
            onChange={(e) => setAsmQuery(e.target.value)}
          />
        </label>

        <div className="form-grid-3">
          <label className="field">
            Token 总预算上限
            <input
              type="text"
              data-testid="input-token-budget"
              value={tokenBudget}
              onChange={(e) => setTokenBudget(e.target.value)}
            />
          </label>
          <label className="field">
            知识库检索范围
            <select
              data-testid="select-assemble-kb"
              value={asmKbId}
              onChange={(e) => setAsmKbId(e.target.value)}
            >
              <option value="">全部知识库</option>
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
              知识库
            </label>
            <label className="toggle-item">
              <input
                type="checkbox"
                checked={includeMemory}
                onChange={(e) => setIncludeMemory(e.target.checked)}
              />
              分层记忆
            </label>
            <label className="toggle-item">
              <input
                type="checkbox"
                checked={includeSkills}
                onChange={(e) => setIncludeSkills(e.target.checked)}
              />
              技能路由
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
            {busyAction === "assemble" ? "正在装配上下文..." : "装配统一上下文"}
          </button>
          {bundle && (
            <button type="button" className="btn" onClick={() => void copyCompiledContext()}>
              复制编译结果
            </button>
          )}
        </div>

        {bundle && (
          <div style={{ marginTop: 16 }} data-testid="context-bundle-result">
            <div className="card-header" style={{ marginBottom: 8 }}>
              <h3>
                Token 预算使用量：{" "}
                <span className="mono" data-testid="token-usage-summary">
                  {bundle.token_usage.total} / {bundle.token_budget}
                </span>
              </h3>
              <div className="badge-row">
                <span className={`badge ${bundle.token_usage.total <= bundle.token_budget ? "ok" : "err"}`}>
                  {bundle.token_usage.truncated ? "已按预算安全截断" : "在预算范围内"}
                </span>
                <span className="badge info">知识耗时: {bundle.latency_breakdown.knowledge_ms.toFixed(1)}ms</span>
                <span className="badge purple">记忆耗时: {bundle.latency_breakdown.memory_ms.toFixed(1)}ms</span>
                <span className="badge ok">技能耗时: {bundle.latency_breakdown.skill_ms.toFixed(1)}ms</span>
                <span className="badge">
                  网关总耗时: {(bundle.latency_breakdown.gateway_ms ?? bundle.latency_breakdown.total_ms).toFixed(1)}ms
                </span>
              </div>
            </div>

            <div className="latency-bar" data-testid="token-budget-bar" aria-label="Token 预算占比条">
              <div
                title={`知识库: ${bundle.token_usage.knowledge} tokens`}
                style={{ width: `${Math.min(100, (bundle.token_usage.knowledge / budgetDenom) * 100)}%`, background: "#38bdf8" }}
              />
              <div
                title={`分层记忆: ${bundle.token_usage.memory} tokens`}
                style={{ width: `${Math.min(100, (bundle.token_usage.memory / budgetDenom) * 100)}%`, background: "#a78bfa" }}
              />
              <div
                title={`技能指令: ${bundle.token_usage.skills} tokens`}
                style={{ width: `${Math.min(100, (bundle.token_usage.skills / budgetDenom) * 100)}%`, background: "#22c55e" }}
              />
            </div>
            <div className="latency-legend" style={{ marginBottom: 6 }}>
              <span>
                <span className="legend-dot" style={{ background: "#38bdf8" }} />
                知识库: {bundle.token_usage.knowledge} tok
              </span>
              <span>
                <span className="legend-dot" style={{ background: "#a78bfa" }} />
                分层记忆: {bundle.token_usage.memory} tok（命中 {bundle.memories.length} 条）
              </span>
              <span>
                <span className="legend-dot" style={{ background: "#22c55e" }} />
                技能指令: {bundle.token_usage.skills} tok（命中 {bundle.skills.matched_skills.length} 项）
              </span>
            </div>
            <div className="muted" style={{ fontSize: 12, marginBottom: 14 }} data-testid="token-overhead-note">
              说明：总计 {bundle.token_usage.total} tok 与三项正文之和（
              {bundle.token_usage.knowledge + bundle.token_usage.memory + bundle.token_usage.skills} tok）的差额{" "}
              <span className="mono">{tokenOverhead} tok</span> 为 Markdown 分节结构标题包装开销（如{" "}
              <span className="mono">## Grounded Knowledge</span>）。
            </div>

            <div className="grid-2">
              <div>
                <h3 style={{ marginBottom: 6 }}>三支柱命中摘要</h3>
                <div className={knowledgeAlertClass} data-testid="pillar-knowledge" style={{ marginBottom: 8 }}>
                  <strong>知识库 (Knowledge)：</strong>{" "}
                  {!bundle.knowledge.enabled
                    ? "已关闭（未参与本次装配）"
                    : bundle.knowledge.abstained
                      ? `触发拒答：${formatAbstentionReasonZh(bundle.knowledge.abstention_reason)}`
                      : `命中 ${bundle.knowledge.citations.length} 条可追溯引用（${GENERATION_MODE_ZH[bundle.knowledge.generation_mode] || bundle.knowledge.generation_mode}）`}
                </div>
                <div className={memoryAlertClass} data-testid="pillar-memory" style={{ marginBottom: 8 }}>
                  <strong>分层记忆 ({bundle.user_id})：</strong>{" "}
                  {!includeMemory
                    ? "已关闭（未参与本次装配）"
                    : bundle.memories.length > 0
                      ? bundle.memories
                          .map((m) => `${MEMORY_TYPE_ZH[m.memory_type] || m.memory_type}:${m.memory_key || m.memory_id}`)
                          .join("、")
                      : "未命中有效个人记忆（空命中）"}
                </div>
                <div className={skillsAlertClass} data-testid="pillar-skills" style={{ marginBottom: 0 }}>
                  <strong>技能路由 (Skills)：</strong>{" "}
                  {!bundle.skills.enabled
                    ? "已关闭（未参与本次装配）"
                    : bundle.skills.abstained
                      ? `触发拒答：${formatAbstentionReasonZh(bundle.skills.abstention_reason)}`
                      : bundle.skills.matched_skills.length > 0
                        ? bundle.skills.matched_skills.map((s) => `${s.skill_id}@${s.version}`).join("、")
                        : "未命中匹配技能（空命中）"}
                </div>
              </div>

              <div>
                <h3 style={{ marginBottom: 6 }}>编译后的提示词上下文（可直接注入 Agent 系统提示词或外部 MCP 工具）</h3>
                <pre className="log-pre" data-testid="compiled-prompt-context" style={{ maxHeight: 240 }}>
                  {bundle.compiled_prompt_context || "（空上下文输出）"}
                </pre>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* 技能注册表 + 意图路由器 */}
      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h2>注册 SKILL.md 技能包</h2>
            <div className="btn-row">
              <button
                type="button"
                className="btn"
                data-testid="btn-load-sample-hsm"
                onClick={() => setSkillMarkdown(SAMPLE_HSM_SKILL_MD)}
              >
                载入 HSM 排障样例
              </button>
              <button
                type="button"
                className="btn"
                data-testid="btn-load-sample-exec"
                onClick={() => setSkillMarkdown(SAMPLE_EXEC_SKILL_MD)}
              >
                载入高管并购样例
              </button>
            </div>
          </div>

          <div className="info-strip" data-testid="skill-security-boundary">
            <strong>安全边界声明：</strong>
            <span className="mono">SKILL.md</span> 仅由 YAML 元数据与 Markdown 文本指令组成，系统<strong>仅将其作为只读数据索引与路由检索，绝不执行任何代码或脚本</strong>。
          </div>

          <label className="field" style={{ marginBottom: 8 }}>
            上传本地 SKILL.md 文件（可选）
            <input type="file" accept=".md,.markdown" onChange={handleSkillFilePick} disabled={!canWrite} />
          </label>

          <label className="field" style={{ marginBottom: 10 }}>
            SKILL.md 内容（YAML 元数据 + Markdown 指令，仅作数据检索不执行代码）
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
            {busyAction === "register" ? "注册中..." : "注册 SKILL.md"}
          </button>
        </div>

        <div className="card">
          <div className="card-header">
            <h2>ACL 过滤技能意图路由器</h2>
            <span className="badge purple">触发词 + 词法 + 向量 + 拒答护栏</span>
          </div>

          <div className="info-strip">
            路由器严格按当前身份 ACL 权限过滤候选技能，综合<strong>触发词分 (trig)</strong>、<strong>词法分 (lex)</strong> 与
            <strong>向量分 (vec)</strong> 计算路由得分；无授权技能或低于阈值时安全拒答。
          </div>

          <label className="field" style={{ marginBottom: 10 }}>
            测试路由查询语句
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
              {busyAction === "route" ? "路由匹配中..." : "测试技能路由"}
            </button>
          </div>

          {routeResult && (
            <div data-testid="skill-route-results">
              <div className="badge-row" style={{ marginBottom: 10 }}>
                {routeResult.abstained ? (
                  <span className="badge warn" data-testid="skill-route-abstained">
                    触发拒答：{formatAbstentionReasonZh(routeResult.abstention_reason)}
                  </span>
                ) : (
                  <span className="badge ok" data-testid="skill-route-matched">
                    路由命中（{routeResult.matched_skills.length} 项）
                  </span>
                )}
                <span className="badge info">耗时 {routeResult.latency_ms.toFixed(2)}ms</span>
              </div>

              {routeResult.matched_skills.map((hit) => (
                <div key={hit.skill_id} className="kb-card" style={{ marginBottom: 8, cursor: "default" }}>
                  <div className="card-header" style={{ marginBottom: 4 }}>
                    <strong>
                      {hit.name} <span className="mono muted">({hit.skill_id}@{hit.version})</span>
                    </strong>
                    <span className="badge ok">综合分: {hit.final_score.toFixed(3)}</span>
                  </div>
                  <div className="mono muted" style={{ fontSize: 11, marginBottom: 4 }}>
                    触发词 (trig)={hit.trigger_score.toFixed(2)} · 词法 (lex)={hit.lexical_score.toFixed(2)} · 向量 (vec)=
                    {hit.vector_score.toFixed(2)}
                    {hit.matched_triggers.length > 0 ? ` · 命中触发词=[${hit.matched_triggers.join(", ")}]` : ""}
                  </div>
                  <div style={{ fontSize: 12 }}>{hit.description}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* 已注册技能列表 */}
      <div className="card">
        <div className="card-header">
          <h3>已注册技能列表（共 {skills.length} 项）</h3>
          <button type="button" className="btn" onClick={() => void loadSkillsAndKbs()}>
            刷新列表
          </button>
        </div>

        <div className="table-scroll-hint">窄屏下表格支持左右滑动查看完整列 ↔</div>
        <div className="table-wrap">
          <table data-testid="skills-table">
            <thead>
              <tr>
                <th>技能 ID 与名称</th>
                <th>版本</th>
                <th>触发词 (Triggers)</th>
                <th>ACL 权限</th>
                <th>状态</th>
                <th>操作</th>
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
                      {formatLifecycleZh(sk.status)}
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
                      删除
                    </button>
                  </td>
                </tr>
              ))}
              {skills.length === 0 && (
                <tr>
                  <td colSpan={6} className="muted">
                    当前租户 {tenantId} 尚未注册任何已授权技能。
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
