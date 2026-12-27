# Know AI — System Architecture & Engineering Specification (Phase 1)

## 1. Mapping Volcengine veKnow's 4-Layer Architecture to Go + Python

Know AI separates **high-concurrency control-plane / incremental synchronization** (Go `services/gateway-sync`) from **knowledge compilation, graph modeling, hybrid retrieval, cross-encoder reranking, and evaluation** (Python `services/knowledge-engine`).

```text
Upstream Sources (Confluence / Git / Policy Portal / Runbooks)
         │
         ▼
┌──────────────────────────────────────────────────────────────────────┐
│ L1. Go Gateway & Incremental Sync Engine (services/gateway-sync)     │
│  - HTTP Gateway: /healthz, /v1/ingest, /v1/sync/reconcile,           │
│                  /v1/query, /v1/metrics (P50/P95 latency)            │
│  - EventBus: idempotent dedup (doc_id+content_hash+op), offset, DLQ  │
│  - Reconciler: source snapshot vs synced state diff -> 0 dup writes  │
│  - Tenant/ACL boundary enforcement & HTTP client timeouts            │
└──────────────────────────────┬───────────────────────────────────────┘
                               │ HTTP/JSON (/internal/compile_upsert,
                               │            /internal/delete, /internal/query)
                               ▼
┌──────────────────────────────────────────────────────────────────────┐
│ L2. Knowledge Compilation & Governance (know_ai/compiler)            │
│  - MarkdownStructureParser: heading breadcrumbs + header-intact      │
│    table chunking (never orphans table rows)                         │
│  - OntologyGraphBuilder: entities, EN/ZH aliases, typed edges        │
│    (SUPERSEDES, DEPENDS_ON, BELONGS_TO, REQUIRES, CONFLICTS_WITH)    │
│  - VersionGovernanceEngine: doc_family latest-version resolution     │
│    (active/deprecated/expired) + active policy conflict detection    │
├──────────────────────────────────────────────────────────────────────┤
│ L3. Hybrid Retrieval & Cross-Encoder Reranking (know_ai/retrieval)   │
│  - Okapi BM25 (CJK + English + code/error-ID tokenizer)              │
│  - Dense Vector Retriever (deterministic offline embedder; Qdrant    │
│    adapter stub for Phase 2)                                         │
│  - Graph Retriever (entity/alias resolution -> 1-2 hop expansion)    │
│  - RRF Fusion (k=60) + Pairwise Cross-Encoder Reranker               │
│  - Mandatory ACL & Lifecycle Filter + per-stage ms telemetry         │
├──────────────────────────────────────────────────────────────────────┤
│ L4. Grounded Generation & Abstention Gate (know_ai/generation)       │
│  - Inline traceable citations: [doc_id@version §section_path]        │
│  - Active policy conflict warnings surfaced explicitly               │
│  - Calibrated Abstention Gate (threshold + identifier + grounding)   │
└──────────────────────────────────────────────────────────────────────┘
```

## 2. API & Event Contracts

### 2.1 Canonical `DocumentEnvelope`
Shared identically between Go (`internal/model/types.go`) and Python (`know_ai/models.py`):
- `doc_id` (string, required): Unique document identifier within tenant.
- `doc_family` (string): Logical policy/spec lineage identifier used for version deprecation.
- `source` (string): Upstream connector name (`confluence`, `git-docs`, `policy-portal`, etc.).
- `tenant_id` (string, required): Strict isolation boundary.
- `acl_scopes` (string[], required on gateway): Sorted deduplicated role/scope claims required to view chunks.
- `version` (string): Semantic version (`v1.0`, `v2.0`, etc.).
- `effective_at` / `expires_at` (ISO-8601 UTC timestamps).
- `content_hash` (SHA-256 hex): Deterministic digest over `raw_content + "\x00v:" + version + "\x00acl:" + sorted_acl_scopes`, matching across Go and Python.
- `raw_content` (string) & `metadata` (object: `title`, `primary_entity`, `aliases`, `depends_on`, `requires`, `belongs_to`, `policy_topic`, `policy_value`, `conflicts_with`).

### 2.2 Incremental Sync Event & Reconciler Semantics
- **Sync Operations**: `UPSERT`, `DELETE`, `REINDEX`.
- **Idempotency Key**: `tenant_id|doc_id|content_hash|op`. Re-publishing an unchanged `UPSERT` increments `dedup_skipped` and produces zero downstream engine writes.
- **Retry & DLQ**: `MemoryEventBus` retries transient downstream failures up to `maxRetries`, advancing the consumer offset and quarantining permanent failures into `DLQ` (releasing the dedup key so subsequent reconciliation or replay can heal the drift).
- **Reconciliation**: `POST /v1/sync/reconcile` diffs an upstream inventory snapshot against `IndexState`:
  - `MISSING` -> compensating `UPSERT`
  - `STALE_HASH` -> compensating `UPSERT`
  - `ORPHAN_DELETE` -> compensating `DELETE`
  - Re-running reconciliation on an unchanged inventory snapshot emits `0` events and applies `0` writes.

### 2.3 Gateway & Internal HTTP Endpoints
- **Go Gateway (`services/gateway-sync`)**:
  - `GET /healthz`: Reports gateway and downstream Knowledge Engine health.
  - `POST /v1/ingest`: Accepts single envelope, batch `{"documents": [...]}`, or `{"op": "DELETE", "tenant_id": ..., "doc_id": ...}`.
  - `POST /v1/sync/reconcile`: Runs snapshot drift reconciliation and returns `ReconcileReport`.
  - `POST /v1/query`: Validates `query`, `tenant_id`, non-empty `acl_scopes`, optional `X-Tenant-ID` header match (403 on mismatch), forwards to Knowledge Engine with timeout (504 on timeout, 502 on upstream failure), and records latency metrics.
  - `GET /v1/metrics`: Exposes rolling `p50_latency_ms`, `p95_latency_ms`, `total_queries`, `error_queries`, `abstained_queries`, `sync_events_published`, `sync_events_applied`, `sync_dedup_skipped`, `consumer_offset`, and `dlq_size`.
- **Python Knowledge Engine (`services/knowledge-engine`)**:
  - `GET /healthz`, `GET /internal/stats`, `GET /internal/documents`
  - `POST /internal/compile_upsert`
  - `POST /internal/delete`
  - `POST /internal/query`

## 3. ACL, Multi-Tenant & Lifecycle Governance Model

1. **Tenant Isolation (Defense in Depth)**:
   - Gateway boundary rejects `X-Tenant-ID` vs body `tenant_id` mismatches with HTTP 403 before contacting the engine.
   - Knowledge Engine filters every BM25, Vector, and Graph candidate via `is_chunk_authorized(chunk, tenant_id, acl_scopes)` before scoring/fusion.
   - Cross-tenant deletes return HTTP 403 (`PermissionError`).
2. **Version Lifecycle Governance**:
   - Within each `(tenant_id, doc_family)`, expired docs (`expires_at < reference_time`) become `expired`; the highest `(semver_tuple, effective_at, doc_id)` becomes `active`; all older versions become `deprecated` with a `SUPERSEDES` graph edge.
   - Retrieval excludes `deprecated` and `expired` chunks by default (`include_deprecated=False`).
3. **Active Conflict Detection**:
   - Active docs in different `doc_family` lineages that share a `policy_topic` with conflicting policy signatures (or declare explicit `conflicts_with`) are BOTH marked `conflicted` with a `CONFLICTS_WITH` graph edge, and queries hitting them surface explicit `conflict_warnings`.

## 4. Latency Instrumentation

Every `QueryResponse` includes `latency_ms` with millisecond granularity:
- `bm25_ms`, `vector_ms`, `graph_ms`, `fusion_ms`, `rerank_ms`, `generation_ms`, `total_ms` (Python Knowledge Engine)
- `gateway_ms` (end-to-end Go Gateway round-trip)
- Aggregated P50 and P95 latencies are exposed via Go Gateway `/v1/metrics` and reported per ablation split.

## 5. Golden Dataset Evaluation Methodology

- **Corpus (`data/corpus_v1`, v1.0.0)**: 21 enterprise Markdown documents covering architecture specs with 2-hop dependency chains, operational runbooks with exact error codes, multi-row SLA/KPI/quota tables, V1->V2 deprecated policy pairs, an active vendor VPN conflict pair, and ACL-restricted executive/HR documents.
- **Dataset Splits (`data/golden_dataset_v1`, v1.0.0)**: Strictly disjoint `dev_regression.json` (21 queries: 3 per 7 categories) and `blind_holdout.json` (14 queries: 2 per 7 categories), verified automatically by unit tests (`test_golden_dataset_dev_and_holdout_strictly_disjoint`).
- **Controlled Ablations**:
  - `B0_vector_only`: Dense Vector only.
  - `B1_hybrid_bm25_vector`: BM25 + Dense Vector + RRF.
  - `B2_hybrid_bm25_vector_graph`: BM25 + Dense Vector + 1-2 hop Graph + RRF.
  - `B3_full_veknow_pipeline`: 3-Way Hybrid + Version Governance + Cross-Encoder Reranking + Abstention Gate.
- **Key Empirical Observation**: Adding unranked 3-way Graph expansion (`B2`) widens multi-hop recall candidates but slightly reduces raw RRF MRR@5 until pairwise Cross-Encoder reranking and Version Governance (`B3`) re-score the fused pool, recovering top-rank precision while reducing Hallucination Rate to `0.0000` and raising Abstention Accuracy to `1.0000` across both `dev_regression` and `blind_holdout`.

## 6. Known Limitations, Risks & Rollback Plan

### Known Limitations (Phase 1 Scope)
- **Offline Embeddings & Reranker**: `DeterministicDenseEmbedder` and `DeterministicCrossEncoder` run 100% offline with zero network/API cost, trading deep neural paraphrase nuance for deterministic CI reproducibility. Phase 2 swaps in `QdrantVectorStoreAdapter` + neural embeddings and `SentenceTransformersCrossEncoder`.
- **In-Memory State**: `MemoryEventBus`, `IndexState`, `InMemoryVectorStore`, and `InMemoryGraphStore` reset on process restart; `deploy/docker-compose.yml` provides the Phase 2 Kafka + Qdrant + Neo4j topology.
- **Extractive Grounding**: Phase 1 `GroundedAnswerBuilder` synthesizes citation-backed extractive snippets rather than invoking a generative LLM (zero hallucinated prose, but more terse than an LLM synthesizer).

### Risks & Mitigations
- **Conflict false positives/negatives**: Heuristic numeric extraction on `policy_topic` works well for explicit thresholds (`8 hours` vs `24 hours`), while nuanced natural-language contradictions will require an NLI/LLM verifier in Phase 2.
- **Graph hub dilution**: Highly connected team/service nodes can introduce noisy 2-hop candidates in raw RRF; mitigated via entity-specificity weighting, primary-entity boosting, and mandatory Cross-Encoder reranking (`B3`).

### Rollback Plan
- Phase 1 is completely self-contained inside `/Users/zhenjietang/Documents/SynologyDrive/workspace/active/know-ai` with no external database migrations, no remote git commits, and no production traffic changes.
- **Project rollback**: Remove the `know-ai` directory cleanly (`rm -rf /Users/zhenjietang/Documents/SynologyDrive/workspace/active/know-ai`) without impacting any other workspace project.
- **Local Go toolchain rollback (if desired)**: Remove `~/.local/go`, `~/.local/bin/go`, and `~/.local/bin/gofmt`.
- **Runtime pipeline rollback (Phase 2 feature flags)**: Every retrieval stage (`enable_bm25`, `enable_vector`, `enable_graph`, `enable_version_governance`, `enable_reranker`, `enable_abstention_gate`) can be toggled independently via `PipelineConfig` for instant canary rollback.
