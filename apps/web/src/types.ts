export interface LatencyBreakdown {
  bm25_ms: number;
  vector_ms: number;
  graph_ms: number;
  fusion_ms: number;
  rerank_ms: number;
  generation_ms: number;
  total_ms: number;
  gateway_ms?: number;
}

export interface Citation {
  tag: string;
  doc_id: string;
  version: string;
  section_path: string;
  chunk_id: string;
  score: number;
  lifecycle_status: string;
  excerpt: string;
}

export interface RetrievedChunk {
  chunk_id: string;
  doc_id: string;
  doc_family: string;
  version: string;
  section_path: string;
  chunk_type: string;
  lifecycle_status: string;
  conflict_doc_ids: string[];
  bm25_score: number;
  vector_score: number;
  graph_score: number;
  rrf_score: number;
  rerank_score: number;
  sources: string[];
  graph_paths: string[];
  citation_tag: string;
  excerpt: string;
}

export interface QueryRequestPayload {
  query: string;
  tenant_id: string;
  acl_scopes: string[];
  top_k?: number;
  include_deprecated?: boolean;
  enable_bm25?: boolean;
  enable_vector?: boolean;
  enable_graph?: boolean;
  enable_rerank?: boolean;
}

export interface QueryResponse {
  query: string;
  answer: string;
  abstained: boolean;
  abstention_reason: string | null;
  confidence: number;
  citations: Citation[];
  conflict_warnings: string[];
  retrieved_chunks: RetrievedChunk[];
  latency_ms: LatencyBreakdown;
  generation_mode?: "extractive" | "llm_grounded" | "extractive_fallback" | string;
  generator_model?: string;
  fallback_reason?: string | null;
}

export interface BackendMeta {
  backend: string;
  status?: string;
  model?: string;
  uri?: string;
  collection?: string;
  sync_topic?: string;
  dlq_topic?: string;
  [key: string]: unknown;
}

export interface JWTClaims {
  sub: string;
  iss: string;
  exp: number;
  nbf?: number;
  iat?: number;
  tenant_id: string;
  acl_scopes: string[];
  roles: string[];
}

export interface DevTokenResponse {
  token: string;
  token_type: string;
  persona: string;
  expires_in: number;
  claims: JWTClaims;
}

export interface AuthState {
  mode: "dev-header" | "jwt";
  devAuthEnabled: boolean;
  persona: string;
  token: string | null;
  claims: Partial<JWTClaims> | null;
}

export interface HealthzResponse {
  status: string;
  service: string;
  engine_status: string;
  auth_mode?: string;
  dev_auth_enabled?: boolean;
  dev_samples_enabled?: boolean;
  hydrated_index_docs?: number;
  engine_hydration?: {
    hydrated_docs: number;
    hydrated_chunks: number;
    hydrated_ontology_terms: number;
  };
  event_bus_backend?: string;
  event_bus?: BackendMeta;
  engine_backends?: {
    embedder?: BackendMeta;
    vector_store?: BackendMeta;
    graph_store?: BackendMeta;
    reranker?: BackendMeta;
    generator?: BackendMeta;
  };
}

export interface MetricsSnapshot {
  total_queries: number;
  error_queries: number;
  abstained_queries: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  sync_events_published: number;
  sync_events_applied: number;
  sync_dedup_skipped: number;
  consumer_offset: number;
  dlq_size: number;
  event_bus_backend: string;
  backends?: Record<string, BackendMeta>;
}

export interface OverviewDocument {
  doc_id: string;
  doc_family: string;
  tenant_id: string;
  version: string;
  content_hash: string;
  chunk_count: number;
  acl_scopes: string[];
  lifecycle_status: string;
  conflict_doc_ids: string[];
}

export interface GraphNode {
  entity_id: string;
  name: string;
  entity_type: string;
  tenant_id: string;
  aliases: string[];
}

export interface GraphEdge {
  source_id: string;
  relation: string;
  target_id: string;
  doc_id: string;
  tenant_id: string;
  weight: number;
}

export interface OverviewResponse {
  service: string;
  tenant_id?: string | null;
  hydrated_docs?: number;
  hydrated_chunks?: number;
  hydrated_ontology_terms?: number;
  event_bus_backend?: string;
  event_bus?: BackendMeta;
  backends?: {
    embedder?: BackendMeta;
    vector_store?: BackendMeta;
    graph_store?: BackendMeta;
    reranker?: BackendMeta;
    generator?: BackendMeta;
  };
  corpus: {
    documents: number;
    chunks: number;
    write_count: number;
    noop_count: number;
    hydrated_docs?: number;
    hydrated_chunks?: number;
    hydrated_ontology_terms?: number;
    document_list: OverviewDocument[];
  };
  lifecycle_counts: Record<string, number>;
  graph: {
    stats: {
      entities: number;
      edges: number;
      chunk_entity_links: number;
    };
    nodes: GraphNode[];
    edges: GraphEdge[];
  };
}

export interface DocumentEnvelope {
  doc_id: string;
  doc_family: string;
  source: string;
  tenant_id: string;
  acl_scopes: string[];
  version: string;
  effective_at: string;
  expires_at?: string | null;
  content_hash?: string;
  raw_content: string;
  metadata?: Record<string, unknown>;
}

export interface CorpusSamplesResponse {
  corpus_version: string;
  tenant_id: string;
  reference_time?: string;
  documents: DocumentEnvelope[];
  ontology_terms?: Array<Record<string, unknown>>;
}

export interface AblationMetrics {
  recall_at_3: number;
  mrr_at_5: number;
  abstention_accuracy: number;
  hallucination_rate: number;
  citation_support_rate: number;
  acl_leak_count: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
}

export interface LanguageBucket {
  total: number;
  answerable: number;
  abstain: number;
  recall_at_3: number | null;
  mrr_at_5: number | null;
  citation_support_rate: number | null;
  abstention_accuracy: number | null;
  hallucination_rate: number | null;
}

export interface AblationConfigResult {
  split: string;
  description?: string;
  reranker_backend?: string;
  denominators: {
    total_queries: number;
    answerable_queries: number;
    abstain_queries: number;
  };
  metrics: AblationMetrics;
  language_breakdown?: Record<string, LanguageBucket>;
}

export interface AblationReport {
  ablation_version?: string;
  source_file?: string;
  generated_at_utc: string;
  corpus_version: string;
  dataset_version: string;
  cross_encoder_model?: string | null;
  embedding_model?: string | null;
  embedding_dimension?: number;
  corpus_stats: {
    documents: number;
    chunks: number;
    lifecycle_counts: Record<string, number>;
    graph: { entities: number; edges: number };
  };
  splits: Record<string, Record<string, AblationConfigResult>>;
}
