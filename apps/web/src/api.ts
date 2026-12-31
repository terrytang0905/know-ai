import type {
  AblationReport,
  CorpusSamplesResponse,
  DevTokenResponse,
  DocumentEnvelope,
  HealthzResponse,
  JWTClaims,
  MetricsSnapshot,
  OverviewResponse,
  QueryRequestPayload,
  QueryResponse,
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

  reconcile(tenantId: string, documents: DocumentEnvelope[]): Promise<Record<string, unknown>> {
    return requestJSON<Record<string, unknown>>("/v1/sync/reconcile", {
      method: "POST",
      headers: { "X-Tenant-ID": tenantId },
      body: JSON.stringify({ tenant_id: tenantId, documents }),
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
};
