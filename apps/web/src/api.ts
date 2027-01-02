import type {
  AblationReport,
  ConnectorDeleteResponse,
  ConnectorListResponse,
  ConnectorRunsResponse,
  ConnectorTestResult,
  ConnectorUpsertPayload,
  ConnectorView,
  ContextBundleResponse,
  CorpusSamplesResponse,
  DevTokenResponse,
  DocumentEnvelope,
  HealthzResponse,
  JWTClaims,
  KBDocumentsResponse,
  KBListResponse,
  KnowledgeBase,
  MemoryConsolidateResponse,
  MemoryListResponse,
  MemorySearchResponse,
  MemoryWritePayload,
  MemoryWriteResponse,
  MetricsSnapshot,
  OverviewResponse,
  QueryRequestPayload,
  QueryResponse,
  SkillListResponse,
  SkillRegisterResponse,
  SkillRouteResponse,
  SyncRunRecord,
  UploadDocumentPayload,
  UploadDocumentResponse,
} from "./types";

const API_BASE = (import.meta.env.VITE_API_BASE as string | undefined) || "";

let activeAuthToken: string | null = null;

export function setAuthToken(token: string | null): void {
  activeAuthToken = token && token.trim() ? token.trim() : null;
}

export function getAuthToken(): string | null {
  return activeAuthToken;
}

export function decodeJwtPayload(token: string): Partial<JWTClaims> | null {
  const parts = token.trim().split(".");
  if (parts.length !== 3 || !parts[1]) return null;
  try {
    const b64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = b64 + "=".repeat((4 - (b64.length % 4)) % 4);
    const decoded = atob(padded);
    const parsed = JSON.parse(decoded);
    if (parsed && typeof parsed === "object") {
      return parsed as Partial<JWTClaims>;
    }
    return null;
  } catch {
    return null;
  }
}

async function requestJSON<T>(
  path: string,
  options: RequestInit = {},
  includeAuth = true,
): Promise<T> {
  const extraHeaders: Record<string, string> = {};
  if (includeAuth && activeAuthToken && path.startsWith("/v1/")) {
    extraHeaders["Authorization"] = `Bearer ${activeAuthToken}`;
  }
  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...extraHeaders,
      ...(options.headers || {}),
    },
  });
  const text = await res.text();
  let parsed: unknown = {};
  if (text.trim()) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = { error: text };
    }
  }
  if (!res.ok) {
    const errMsg =
      typeof parsed === "object" && parsed !== null && "error" in parsed
        ? String((parsed as { error: unknown }).error)
        : `HTTP ${res.status}`;
    throw new Error(`${errMsg} (HTTP ${res.status})`);
  }
  return parsed as T;
}

export const api = {
  healthz(): Promise<HealthzResponse> {
    return requestJSON<HealthzResponse>("/healthz", {}, false);
  },

  mintDevToken(persona: string): Promise<DevTokenResponse> {
    return requestJSON<DevTokenResponse>(
      "/v1/auth/dev-token",
      {
        method: "POST",
        body: JSON.stringify({ persona }),
      },
      false,
    );
  },

  metrics(): Promise<MetricsSnapshot> {
    return requestJSON<MetricsSnapshot>("/v1/metrics");
  },

  overview(tenantId?: string): Promise<OverviewResponse> {
    const qs = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : "";
    return requestJSON<OverviewResponse>(`/v1/corpus/overview${qs}`, {
      headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
    });
  },

  corpusSamples(): Promise<CorpusSamplesResponse> {
    return requestJSON<CorpusSamplesResponse>("/v1/corpus/samples");
  },

  ablations(): Promise<AblationReport> {
    return requestJSON<AblationReport>("/v1/eval/ablations");
  },

  query(payload: QueryRequestPayload, headerTenant?: string): Promise<QueryResponse> {
    const headers: Record<string, string> = {};
    if (headerTenant) {
      headers["X-Tenant-ID"] = headerTenant;
    }
    return requestJSON<QueryResponse>("/v1/query", {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
    });
  },

  ingestBatch(documents: DocumentEnvelope[]): Promise<Record<string, unknown>> {
    return requestJSON<Record<string, unknown>>("/v1/ingest", {
      method: "POST",
      body: JSON.stringify({ documents }),
    });
  },

  deleteDoc(tenantId: string, docId: string): Promise<Record<string, unknown>> {
    return requestJSON<Record<string, unknown>>("/v1/ingest", {
      method: "POST",
      headers: { "X-Tenant-ID": tenantId },
      body: JSON.stringify({ op: "DELETE", tenant_id: tenantId, doc_id: docId }),
    });
  },

  reconcile(
    tenantId: string,
    documents: DocumentEnvelope[],
    options?: {
      kb_id?: string;
      source_system?: string;
      source_systems?: string[];
      allow_orphan_delete?: boolean;
    },
  ): Promise<Record<string, unknown>> {
    return requestJSON<Record<string, unknown>>("/v1/sync/reconcile", {
      method: "POST",
      headers: { "X-Tenant-ID": tenantId },
      body: JSON.stringify({
        tenant_id: tenantId,
        documents,
        ...(options || {}),
      }),
    });
  },

  registerOntology(
    tenantId: string,
    terms: Array<Record<string, unknown>>,
  ): Promise<Record<string, unknown>> {
    return requestJSON<Record<string, unknown>>("/v1/ontology", {
      method: "POST",
      headers: { "X-Tenant-ID": tenantId },
      body: JSON.stringify({ tenant_id: tenantId, terms }),
    });
  },

  listKBs(tenantId?: string): Promise<KBListResponse> {
    const qs = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : "";
    return requestJSON<KBListResponse>(`/v1/kbs${qs}`, {
      headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
    });
  },

  createKB(payload: {
    kb_id: string;
    tenant_id: string;
    name: string;
    description?: string;
    default_acl_scopes?: string[];
    source_tags?: string[];
  }): Promise<KnowledgeBase> {
    return requestJSON<KnowledgeBase>("/v1/kbs", {
      method: "POST",
      headers: payload.tenant_id ? { "X-Tenant-ID": payload.tenant_id } : {},
      body: JSON.stringify(payload),
    });
  },

  deleteKB(tenantId: string, kbId: string): Promise<Record<string, unknown>> {
    const qs = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : "";
    return requestJSON<Record<string, unknown>>(
      `/v1/kbs/${encodeURIComponent(kbId)}${qs}`,
      {
        method: "DELETE",
        headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
      },
    );
  },

  listKBDocuments(
    tenantId: string,
    kbId: string,
    status?: string,
  ): Promise<KBDocumentsResponse> {
    const params = new URLSearchParams();
    if (tenantId) params.set("tenant_id", tenantId);
    if (status && status !== "all") params.set("status", status);
    const qs = params.toString() ? `?${params.toString()}` : "";
    return requestJSON<KBDocumentsResponse>(
      `/v1/kbs/${encodeURIComponent(kbId)}/documents${qs}`,
      {
        headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
      },
    );
  },

  uploadKBDocument(
    tenantId: string,
    kbId: string,
    payload: UploadDocumentPayload,
  ): Promise<UploadDocumentResponse> {
    return requestJSON<UploadDocumentResponse>(
      `/v1/kbs/${encodeURIComponent(kbId)}/documents/upload`,
      {
        method: "POST",
        headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
        body: JSON.stringify({ ...payload, tenant_id: tenantId }),
      },
    );
  },

  deleteKBDocument(
    tenantId: string,
    kbId: string,
    docId: string,
  ): Promise<Record<string, unknown>> {
    const qs = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : "";
    return requestJSON<Record<string, unknown>>(
      `/v1/kbs/${encodeURIComponent(kbId)}/documents/${encodeURIComponent(docId)}${qs}`,
      {
        method: "DELETE",
        headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
      },
    );
  },

  listMemories(
    tenantId: string,
    userId: string,
    opts?: { status?: string; memory_type?: string },
  ): Promise<MemoryListResponse> {
    const params = new URLSearchParams();
    if (tenantId) params.set("tenant_id", tenantId);
    if (userId) params.set("user_id", userId);
    if (opts?.status && opts.status !== "all") params.set("status", opts.status);
    if (opts?.memory_type && opts.memory_type !== "all") params.set("memory_type", opts.memory_type);
    const qs = params.toString() ? `?${params.toString()}` : "";
    const headers: Record<string, string> = {};
    if (tenantId) headers["X-Tenant-ID"] = tenantId;
    if (userId) headers["X-User-ID"] = userId;
    return requestJSON<MemoryListResponse>(`/v1/memories${qs}`, { headers });
  },

  writeMemory(
    tenantId: string,
    userId: string,
    payload: MemoryWritePayload,
  ): Promise<MemoryWriteResponse> {
    const headers: Record<string, string> = {};
    if (tenantId) headers["X-Tenant-ID"] = tenantId;
    if (userId) headers["X-User-ID"] = userId;
    return requestJSON<MemoryWriteResponse>("/v1/memories", {
      method: "POST",
      headers,
      body: JSON.stringify({ ...payload, tenant_id: tenantId, user_id: userId }),
    });
  },

  searchMemories(
    tenantId: string,
    userId: string,
    payload: { query: string; top_k?: number; memory_types?: string[]; include_inactive?: boolean },
  ): Promise<MemorySearchResponse> {
    const headers: Record<string, string> = {};
    if (tenantId) headers["X-Tenant-ID"] = tenantId;
    if (userId) headers["X-User-ID"] = userId;
    return requestJSON<MemorySearchResponse>("/v1/memories/search", {
      method: "POST",
      headers,
      body: JSON.stringify({ ...payload, tenant_id: tenantId, user_id: userId }),
    });
  },

  consolidateMemories(
    tenantId: string,
    userId: string,
    payload?: { session_id?: string; max_episodic_before_rollup?: number },
  ): Promise<MemoryConsolidateResponse> {
    const headers: Record<string, string> = {};
    if (tenantId) headers["X-Tenant-ID"] = tenantId;
    if (userId) headers["X-User-ID"] = userId;
    return requestJSON<MemoryConsolidateResponse>("/v1/memories/consolidate", {
      method: "POST",
      headers,
      body: JSON.stringify({ ...(payload || {}), tenant_id: tenantId, user_id: userId }),
    });
  },

  forgetMemory(
    tenantId: string,
    userId: string,
    memoryId: string,
  ): Promise<Record<string, unknown>> {
    const params = new URLSearchParams();
    if (tenantId) params.set("tenant_id", tenantId);
    if (userId) params.set("user_id", userId);
    const qs = params.toString() ? `?${params.toString()}` : "";
    const headers: Record<string, string> = {};
    if (tenantId) headers["X-Tenant-ID"] = tenantId;
    if (userId) headers["X-User-ID"] = userId;
    return requestJSON<Record<string, unknown>>(
      `/v1/memories/${encodeURIComponent(memoryId)}${qs}`,
      { method: "DELETE", headers },
    );
  },

  listSkills(tenantId?: string, status?: string): Promise<SkillListResponse> {
    const params = new URLSearchParams();
    if (tenantId) params.set("tenant_id", tenantId);
    if (status && status !== "all") params.set("status", status);
    const qs = params.toString() ? `?${params.toString()}` : "";
    return requestJSON<SkillListResponse>(`/v1/skills${qs}`, {
      headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
    });
  },

  registerSkill(
    tenantId: string,
    payload: { skill_markdown?: string; skill_id?: string; status?: string; acl_scopes?: string[] },
  ): Promise<SkillRegisterResponse> {
    return requestJSON<SkillRegisterResponse>("/v1/skills", {
      method: "POST",
      headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
      body: JSON.stringify({ ...payload, tenant_id: tenantId }),
    });
  },

  deleteSkill(tenantId: string, skillId: string): Promise<Record<string, unknown>> {
    const qs = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : "";
    return requestJSON<Record<string, unknown>>(
      `/v1/skills/${encodeURIComponent(skillId)}${qs}`,
      {
        method: "DELETE",
        headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
      },
    );
  },

  routeSkills(
    tenantId: string,
    payload: { query: string; acl_scopes?: string[]; top_k?: number },
  ): Promise<SkillRouteResponse> {
    return requestJSON<SkillRouteResponse>("/v1/skills/route", {
      method: "POST",
      headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
      body: JSON.stringify({ ...payload, tenant_id: tenantId }),
    });
  },

  assembleContext(
    tenantId: string,
    userId: string,
    payload: {
      query: string;
      acl_scopes?: string[];
      kb_ids?: string[];
      token_budget?: number;
      include_knowledge?: boolean;
      include_memory?: boolean;
      include_skills?: boolean;
      top_k_knowledge?: number;
      top_k_memory?: number;
      top_k_skills?: number;
    },
  ): Promise<ContextBundleResponse> {
    const headers: Record<string, string> = {};
    if (tenantId) headers["X-Tenant-ID"] = tenantId;
    if (userId) headers["X-User-ID"] = userId;
    return requestJSON<ContextBundleResponse>("/v1/context/assemble", {
      method: "POST",
      headers,
      body: JSON.stringify({ ...payload, tenant_id: tenantId, user_id: userId }),
    });
  },

  listConnectors(tenantId?: string): Promise<ConnectorListResponse> {
    const qs = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : "";
    return requestJSON<ConnectorListResponse>(`/v1/connectors${qs}`, {
      headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
    });
  },

  upsertConnector(payload: ConnectorUpsertPayload): Promise<ConnectorView> {
    return requestJSON<ConnectorView>("/v1/connectors", {
      method: "POST",
      headers: payload.tenant_id ? { "X-Tenant-ID": payload.tenant_id } : {},
      body: JSON.stringify(payload),
    });
  },

  deleteConnector(
    connectorId: string,
    purgeDocs: boolean,
    tenantId?: string,
  ): Promise<ConnectorDeleteResponse> {
    const params = new URLSearchParams();
    if (tenantId) params.set("tenant_id", tenantId);
    if (purgeDocs) params.set("purge_docs", "true");
    const qs = params.toString() ? `?${params.toString()}` : "";
    return requestJSON<ConnectorDeleteResponse>(
      `/v1/connectors/${encodeURIComponent(connectorId)}${qs}`,
      {
        method: "DELETE",
        headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
      },
    );
  },

  testConnector(
    connectorId: string,
    tenantId?: string,
  ): Promise<ConnectorTestResult> {
    const qs = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : "";
    return requestJSON<ConnectorTestResult>(
      `/v1/connectors/${encodeURIComponent(connectorId)}/test${qs}`,
      {
        method: "POST",
        headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
      },
    );
  },

  syncConnector(
    connectorId: string,
    payload: { mode: "incremental" | "full"; dry_run?: boolean },
    tenantId?: string,
  ): Promise<SyncRunRecord> {
    const qs = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : "";
    return requestJSON<SyncRunRecord>(
      `/v1/connectors/${encodeURIComponent(connectorId)}/sync${qs}`,
      {
        method: "POST",
        headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
        body: JSON.stringify(payload),
      },
    );
  },

  listConnectorRuns(
    connectorId: string,
    limit = 20,
    tenantId?: string,
  ): Promise<ConnectorRunsResponse> {
    const params = new URLSearchParams();
    if (tenantId) params.set("tenant_id", tenantId);
    if (limit > 0) params.set("limit", String(limit));
    const qs = params.toString() ? `?${params.toString()}` : "";
    return requestJSON<ConnectorRunsResponse>(
      `/v1/connectors/${encodeURIComponent(connectorId)}/runs${qs}`,
      {
        headers: tenantId ? { "X-Tenant-ID": tenantId } : {},
      },
    );
  },
};
