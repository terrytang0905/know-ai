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
  kb_id?: string;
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
  kb_id?: string;
  kb_ids?: string[];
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
  sub?: string;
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
    hydrated_kbs?: number;
    hydrated_memories?: number;
    hydrated_skills?: number;
  };
  event_bus_backend?: string;
  event_bus?: BackendMeta;
  engine_backends?: {
    embedder?: BackendMeta;
    vector_store?: BackendMeta;
    memory_store?: BackendMeta;
    skill_store?: BackendMeta;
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
  kb_id?: string;
  source?: string;
  source_format?: string;
  effective_at?: string;
  expires_at?: string | null;
  version: string;
  content_hash: string;
  chunk_count: number;
  acl_scopes: string[];
  lifecycle_status: string;
  conflict_doc_ids: string[];
}

export interface KnowledgeBase {
  kb_id: string;
  tenant_id: string;
  name: string;
  description: string;
  default_acl_scopes: string[];
  source_tags: string[];
  created_at: string;
  updated_at: string;
  status: string;
  doc_count: number;
  chunk_count: number;
  lifecycle_counts: Record<string, number>;
}

export interface KBListResponse {
  knowledge_bases: KnowledgeBase[];
}

export interface KBDocumentsResponse {
  kb_id: string;
  tenant_id?: string | null;
  documents: OverviewDocument[];
}

export interface UploadDocumentPayload {
  tenant_id?: string;
  filename: string;
  content: string;
  format?: string;
  doc_id?: string;
  doc_family?: string;
  version?: string;
  acl_scopes?: string[];
  effective_at?: string;
  expires_at?: string | null;
}

export interface UploadDocumentResponse {
  status: string;
  kb_id: string;
  tenant_id: string;
  doc_id: string;
  doc_family: string;
  version: string;
  format: string;
  filename: string;
  content_hash: string;
  acl_scopes: string[];
  published: boolean;
  applied: number;
  dedup_skipped: number;
}

export interface MemoryItem {
  memory_id: string;
  tenant_id: string;
  user_id: string;
  agent_id: string;
  session_id?: string | null;
  memory_type: "episodic" | "semantic" | "profile" | string;
  memory_key?: string | null;
  content: string;
  summary: string;
  content_hash: string;
  importance: number;
  ttl_seconds?: number | null;
  expires_at?: string | null;
  status: "active" | "superseded" | "expired" | "forgotten" | string;
  superseded_by?: string | null;
  created_at: string;
  updated_at: string;
  metadata?: Record<string, unknown>;
}

export interface MemorySearchHit extends MemoryItem {
  lexical_score: number;
  vector_score: number;
  recency_score: number;
  importance_score: number;
  final_score: number;
}

export interface MemoryWritePayload {
  tenant_id?: string;
  user_id?: string;
  agent_id?: string;
  session_id?: string;
  memory_type: string;
  memory_key?: string;
  content: string;
  importance?: number;
  ttl_seconds?: number;
}

export interface MemoryWriteResponse {
  status: string;
  deduplicated: boolean;
  superseded_memory_ids: string[];
  memory: MemoryItem;
}

export interface MemoryListResponse {
  tenant_id?: string | null;
  user_id?: string | null;
  memories: MemoryItem[];
}

export interface MemorySearchResponse {
  query: string;
  tenant_id: string;
  user_id: string;
  hits: MemorySearchHit[];
  total_candidates: number;
  latency_ms: number;
}

export interface MemoryConsolidateResponse {
  status: string;
  tenant_id: string;
  user_id: string;
  expired_count: number;
  deduped_count: number;
  rolled_up_count: number;
  created_summary_ids: string[];
}

export interface SkillSpec {
  skill_id: string;
  tenant_id: string;
  name: string;
  description: string;
  triggers: string[];
  tags: string[];
  input_schema: Record<string, unknown>;
  instructions: string;
  version: string;
  acl_scopes: string[];
  status: "active" | "disabled" | string;
  content_hash: string;
  created_at: string;
  updated_at: string;
}

export interface SkillListResponse {
  tenant_id?: string | null;
  skills: SkillSpec[];
}

export interface SkillRegisterResponse {
  status: string;
  deduplicated: boolean;
  skill: SkillSpec;
}

export interface SkillRouteHit {
  skill_id: string;
  name: string;
  description: string;
  version: string;
  acl_scopes: string[];
  tags: string[];
  triggers: string[];
  matched_triggers: string[];
  trigger_score: number;
  lexical_score: number;
  vector_score: number;
  final_score: number;
  instructions: string;
}

export interface SkillRouteResponse {
  query: string;
  tenant_id: string;
  abstained: boolean;
  abstention_reason: string | null;
  matched_skills: SkillRouteHit[];
  total_candidates: number;
  latency_ms: number;
}

export interface ContextBundleResponse {
  query: string;
  tenant_id: string;
  user_id: string;
  kb_ids: string[];
  knowledge: {
    enabled: boolean;
    abstained: boolean;
    abstention_reason: string | null;
    confidence: number;
    answer: string;
    citations: Citation[];
    conflict_warnings: string[];
    retrieved_chunks: RetrievedChunk[];
    generation_mode: string;
    generator_model?: string;
  };
  memories: MemorySearchHit[];
  skills: {
    enabled: boolean;
    abstained: boolean;
    abstention_reason: string | null;
    matched_skills: SkillRouteHit[];
  };
  compiled_prompt_context: string;
  token_budget: number;
  token_usage: {
    knowledge: number;
    memory: number;
    skills: number;
    total: number;
    truncated: boolean;
  };
  latency_breakdown: {
    knowledge_ms: number;
    memory_ms: number;
    skill_ms: number;
    assembly_ms: number;
    total_ms: number;
    gateway_ms?: number;
  };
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
  hydrated_kbs?: number;
  hydrated_memories?: number;
  hydrated_skills?: number;
  event_bus_backend?: string;
  event_bus?: BackendMeta;
  backends?: {
    embedder?: BackendMeta;
    vector_store?: BackendMeta;
    memory_store?: BackendMeta;
    skill_store?: BackendMeta;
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
  kb_id?: string;
  source_format?: string;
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

export type ConnectorType = "git" | "confluence" | "feishu";

export interface ConnectorSettings {
  repo_path?: string;
  repo_url?: string;
  branch?: string;
  include_globs?: string[];
  exclude_globs?: string[];
  path_prefix?: string;
  max_file_bytes?: number;
  username?: string;
  token_env?: string;
  webhook_secret_env?: string;
  base_url?: string;
  space_key?: string;
  api_mode?: "v2" | "v1" | string;
  auth_mode?: "bearer" | "basic" | string;
  email?: string;
  page_limit?: number;
  cql_filter?: string;
  app_id_env?: string;
  app_secret_env?: string;
  space_id?: string;
  folder_token?: string;
  document_ids?: string[];
  page_size?: number;
}

export interface ConnectorConfig {
  connector_id: string;
  type: ConnectorType;
  name: string;
  tenant_id: string;
  kb_id: string;
  source_system: string;
  acl_scopes: string[];
  enabled: boolean;
  poll_interval_seconds?: number;
  settings: ConnectorSettings;
  created_at?: string;
  updated_at?: string;
}

export interface SyncRunSummary {
  mode: string;
  dry_run: boolean;
  is_full_snapshot: boolean;
  scanned_count: number;
  upserted_count: number;
  deleted_count: number;
  unchanged_count: number;
  skipped_count: number;
  events_emitted: number;
  writes_applied: number;
  dedup_skipped: number;
  dlq_count: number;
}

export interface SyncRunRecord {
  run_id: string;
  tenant_id: string;
  connector_id: string;
  type: string;
  mode: string;
  dry_run: boolean;
  status: "succeeded" | "failed" | "dry_run" | string;
  is_full_snapshot: boolean;
  started_at: string;
  finished_at: string;
  duration_ms: number;
  cursor_before?: string;
  cursor_after?: string;
  scanned_count: number;
  upserted_count: number;
  deleted_count: number;
  unchanged_count: number;
  skipped_count: number;
  events_emitted: number;
  writes_applied: number;
  dedup_skipped: number;
  dlq_count: number;
  planned_upserts?: string[];
  planned_deletes?: string[];
  error?: string;
  notes?: string[];
}

export interface ConnectorCursorState {
  tenant_id: string;
  connector_id: string;
  cursor?: string;
  last_sync_at?: string;
  last_mode?: string;
  last_status?: string;
  last_error?: string;
  last_summary?: SyncRunSummary;
  recent_runs?: SyncRunRecord[];
}

export interface ConnectorView {
  config: ConnectorConfig;
  credential_status: Record<string, boolean>;
  state: ConnectorCursorState;
  known_docs_count: number;
  running: boolean;
  webhook_url?: string;
}

export interface ConnectorTestResult {
  ok: boolean;
  type: string;
  message: string;
  details?: Record<string, unknown>;
  latency_ms: number;
}

export interface ConnectorListResponse {
  tenant_id: string;
  connectors: ConnectorView[];
}

export interface ConnectorUpsertPayload {
  connector_id: string;
  type: ConnectorType;
  name: string;
  tenant_id?: string;
  kb_id?: string;
  source_system?: string;
  acl_scopes: string[];
  enabled: boolean;
  poll_interval_seconds?: number;
  settings: ConnectorSettings;
}

export interface ConnectorRunsResponse {
  tenant_id: string;
  connector_id: string;
  runs: SyncRunRecord[];
}

export interface ConnectorDeleteResponse {
  status: string;
  tenant_id: string;
  connector_id: string;
  purge_docs: boolean;
  purge_report?: Record<string, unknown>;
}
