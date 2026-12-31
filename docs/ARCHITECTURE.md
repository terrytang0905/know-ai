# Know AI — System Architecture & Engineering Specification (Unified Context Platform)

## 1. Mapping Volcengine veKnow's 4-Layer Architecture & Phase 3 Unified Context Pillars

Know AI separates **high-concurrency control-plane, JWT/RBAC auth, and incremental synchronization** (Go `services/gateway-sync`) from **knowledge compilation, graph modeling, hybrid retrieval, layered agent memory, ACL-gated skill routing, token-budgeted context assembly, and evaluation** (Python `services/knowledge-engine`).

In Phase 3, Know AI unifies three strictly namespace-isolated pillars behind a single `/v1/context/assemble` orchestrator:
1. **Knowledge Bases (`knowai_chunks` + Neo4j `:Entity`/`:Chunk`/`:KnowledgeBase`/`:OntologyTerm`)**: Multi-KB tenant spaces, `.md`/`.txt`/`.csv`/`.json` real uploads routed through Kafka/Memory EventBus, hybrid BM25+Vector+Graph retrieval, version governance, and grounded citations.
2. **Layered Agent Memory (`knowai_memories` + Neo4j `:Memory` + `:SUPERSEDES`)**: Strictly `(tenant_id, user_id)` JWT `sub`-isolated `episodic`, `semantic`, and `profile` memories with idempotent dedup, canonical key superseding, hybrid lexical+vector+decay+importance search, TTL consolidation, and explicit forgetting.
3. **ACL-Gated Skills (`knowai_skills` + Neo4j `:Skill`)**: Retrievable, data-only `SKILL.md` instruction packages (zero arbitrary code execution) routed via trigger + lexical + dense vector matching with an abstention gate and strict ACL enforcement (no `"*"` wildcard).

Every external storage/messaging dependency is abstracted behind clean interfaces so the platform switches seamlessly between **Phase 1 zero-dependency offline mode** (default) and **Phase 2A live production infrastructure** (Kafka + Milvus + Neo4j) via environment variables.

```text
Upstream Sources (Confluence / Git / Policy Portal / Runbooks)
         │
         ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ L1. Go Gateway & Incremental Sync Engine (services/gateway-sync)        │
│  - HTTP Gateway: /healthz, /v1/ingest, /v1/sync/reconcile,              │
│                  /v1/query, /v1/metrics, /v1/admin/overview,            │
│                  /v1/corpus/overview                                    │
│  - EventBus Factory (EVENT_BUS_BACKEND=memory|kafka):                   │
│      * MemoryEventBus (Phase 1 default)                                 │
│      * KafkaEventBus (segmentio/kafka-go -> knowai.docs.sync / .dlq)    │
│        keyed by doc_id, consumer group offsets, producer+consumer dedup │
│  - Reconciler: source snapshot vs synced state diff -> 0 dup writes     │
│  - Tenant/ACL boundary enforcement & HTTP client timeouts               │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │ HTTP/JSON (/internal/compile_upsert,
                                │  /internal/delete, /internal/query,
                                │  /internal/overview)
                                ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ L2. Knowledge Compilation & Governance (know_ai/compiler)               │
│  - MarkdownStructureParser: heading breadcrumbs + header-intact         │
│    table chunking (never orphans table rows)                            │
│  - OntologyGraphBuilder: entities, EN/ZH aliases, typed edges           │
│    (SUPERSEDES, DEPENDS_ON, BELONGS_TO, REQUIRES, CONFLICTS_WITH)       │
│  - GraphStore Factory (GRAPH_STORE_BACKEND=memory|neo4j):               │
│      * InMemoryGraphStore (Phase 1 default)                             │
│      * Neo4jGraphStore (neo4j driver, unique Entity/Chunk constraints,  │
│        idempotent upsert_doc_graph, Cypher 1-2 hop traversal)           │
│  - VersionGovernanceEngine: doc_family latest-version resolution        │
│    (active/deprecated/expired) + conflict detection (syncs updates      │
│    to sibling chunks in VectorStore)                                    │
├─────────────────────────────────────────────────────────────────────────┤
│ L3. Hybrid Retrieval & Cross-Encoder Reranking (know_ai/retrieval)      │
│  - Okapi BM25 (CJK + English + code/error-ID tokenizer)                 │
│  - VectorStore Factory (VECTOR_STORE_BACKEND=memory|milvus):            │
│      * InMemoryVectorStore (Phase 1 default)                            │
│      * MilvusVectorStore (pymilvus MilvusClient, COSINE FLAT index,     │
│        Strong consistency, strict tenant/ACL/lifecycle filter exprs)    │
│  - Graph Retriever (entity/alias resolution -> 1-2 hop expansion)       │
│  - RRF Fusion (k=60) + Pairwise Cross-Encoder Reranker                  │
│  - Mandatory ACL & Lifecycle Filter + per-stage ms telemetry            │
├─────────────────────────────────────────────────────────────────────────┤
│ L4. Grounded Generation & Abstention Gate (know_ai/generation)          │
│  - Inline traceable citations: [doc_id@version §section_path]           │
│  - Active policy conflict warnings surfaced explicitly                  │
│  - Calibrated Abstention Gate (threshold + identifier + grounding)      │
└─────────────────────────────────────────────────────────────────────────┘
```

## 2. Backend Selection & Environment Variables

| Component | Env Variable | Default (Phase 1) | Phase 2A / 2B Value | Connection / Model Env Vars |
| --- | --- | --- | --- | --- |
| Go EventBus | `EVENT_BUS_BACKEND` | `memory` | `kafka` | `KAFKA_BROKERS`, `KAFKA_TOPIC_SYNC` (`knowai.docs.sync`), `KAFKA_TOPIC_DLQ` (`knowai.docs.dlq`), `KAFKA_CONSUMER_GROUP` (`knowai-gateway-sync`) |
| Python VectorStore | `VECTOR_STORE_BACKEND` | `memory` | `milvus` | `MILVUS_URI` (`http://127.0.0.1:19530`), `MILVUS_COLLECTION` (`knowai_chunks`), `MILVUS_MEMORY_COLLECTION` (`knowai_memories`), `MILVUS_SKILL_COLLECTION` (`knowai_skills`), `MILVUS_METRIC_TYPE` (`COSINE`) |
| Python GraphStore | `GRAPH_STORE_BACKEND` | `memory` | `neo4j` | `NEO4J_URI` (`bolt://127.0.0.1:7687`), `NEO4J_USER` (`neo4j`), `NEO4J_PASSWORD` |
| Python Embedder | `EMBEDDER_BACKEND` | `deterministic` (256d) | `sentence-transformers` (384d) | `EMBEDDING_MODEL` (`intfloat/multilingual-e5-small`), `EMBEDDING_DEVICE` (`cpu`) |
| Python Reranker | `RERANKER_BACKEND` | `deterministic` | `cross-encoder` | `CROSS_ENCODER_MODEL` (`cross-encoder/ms-marco-MiniLM-L-6-v2`), `CROSS_ENCODER_DEVICE` (`cpu`) |
| Python Generator | `GENERATOR_BACKEND` | `extractive` | `openai-compatible` | `LLM_BASE_URL` (`https://api.deepseek.com/v1`), `LLM_MODEL` (`deepseek-flash`), `LLM_API_KEY` / `DEEPSEEK_API_KEY`, `LLM_TIMEOUT_SEC` (`15.0`) |
| Go Gateway Auth | `AUTH_MODE` | `dev-header` | `jwt` | `JWT_SECRET`, `JWT_ISSUER` (`know-ai`), `ENABLE_DEV_AUTH_TOKEN` (`false` in prod), `ENABLE_DEV_SAMPLES` (`false` in prod) |

See `deploy/.env.example` for local placeholder templates and `deploy/docker-compose.yml` for bounded-memory arm64-compatible Docker Compose definitions (`kafka`, `kafka-init`, `etcd`, `minio`, `milvus`, `neo4j`, plus `--profile app` for containerized services).

## 3. API & Event Contracts

### 3.1 Canonical `DocumentEnvelope`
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

### 3.2 Incremental Sync Event & Reconciler Semantics
- **Sync Operations**: `UPSERT`, `DELETE`, `REINDEX`.
- **Idempotency Key**: `tenant_id|doc_id|content_hash|op`. Both `MemoryEventBus` and `KafkaEventBus` deduplicate on producer publish and consumer apply so repeat ingests, Kafka redeliveries, and repeat reconciliations produce **0 duplicate writes**.
- **Kafka Partitioning & DLQ**: `KafkaEventBus` writes JSON-serialized `SyncEvent` messages keyed by `doc_id` (`kafka.Hash` partitioner) to `knowai.docs.sync`, commits consumer-group offsets synchronously after apply, and publishes unrecoverable failures (after `MaxRetries`) to `knowai.docs.dlq` while releasing the dedup key so reconciliation/replay can heal drift.
- **Reconciliation**: `POST /v1/sync/reconcile` diffs an upstream inventory snapshot against `IndexState`:
  - `MISSING` -> compensating `UPSERT`
  - `STALE_HASH` -> compensating `UPSERT`
  - `ORPHAN_DELETE` -> compensating `DELETE`
  - Re-running reconciliation on an unchanged inventory snapshot emits `0` events and applies `0` writes.

### 3.3 Gateway & Internal HTTP Endpoints
- **Go Gateway (`services/gateway-sync`)**:
  - `GET /healthz`: Reports gateway health, active `event_bus_backend` & Kafka broker connectivity status, and downstream Knowledge Engine backend statuses (`vector_store`, `graph_store`).
  - `POST /v1/ingest`: Accepts single envelope, batch `{"documents": [...]}`, or `{"op": "DELETE", "tenant_id": ..., "doc_id": ...}`.
  - `POST /v1/sync/reconcile`: Runs snapshot drift reconciliation and returns `ReconcileReport`.
  - `POST /v1/query`: Validates `query`, `tenant_id`, non-empty `acl_scopes`, optional `X-Tenant-ID` header match (403 on mismatch), forwards optional per-query retrieval toggles (`enable_bm25`, `enable_vector`, `enable_graph`, `enable_rerank`, `include_deprecated`) to Knowledge Engine with timeout (504 on timeout, 502 on upstream failure), and records latency metrics.
  - `GET /v1/metrics`: Exposes rolling `p50_latency_ms`, `p95_latency_ms`, query/sync counters, `dlq_size`, and active `event_bus_backend`/`backends` metadata (including engine `vector_store`, `graph_store`, and `reranker`).
  - `GET /v1/admin/overview` & `GET /v1/corpus/overview`: Read-only proxy forwarding to Python `/internal/overview` (enforcing `X-Tenant-ID` boundary), enriching with gateway `event_bus` and `gateway_metrics` for the Web Console.
  - `GET /v1/corpus/samples` & `GET /v1/eval/ablations`: Proxies sample corpus envelopes and real measured `ablation_v2.json` (fallback `ablation_v1.json`) to the Web Console.
  - **Localhost CORS**: Allows only `http://localhost:*` and `http://127.0.0.1:*` origins (`Content-Type`, `X-Tenant-ID`) without relaxing tenant/ACL checks.
- **Python Knowledge Engine (`services/knowledge-engine`)**:
  - `GET /healthz`, `GET /internal/stats`, `GET /internal/documents`, `GET /internal/overview`, `GET /internal/corpus/samples`, `GET /internal/eval/ablations`
  - `POST /internal/compile_upsert`, `POST /internal/delete`, `POST /internal/query`, `POST /internal/ontology`
  - `GET /v1/kbs`, `POST /v1/kbs`, `DELETE /v1/kbs/{kb_id}`, `GET /v1/kbs/{kb_id}/documents`, `POST /v1/kbs/{kb_id}/documents/upload` (JSON/base64/multipart -> EventBus), `DELETE /v1/kbs/{kb_id}/documents/{doc_id}`: Phase 3A Multi-KB & real document upload APIs.
  - `POST /v1/memories`, `GET /v1/memories`, `POST /v1/memories/search`, `POST /v1/memories/consolidate`, `DELETE /v1/memories/{memory_id}`: Phase 3B Layered Agent Memory APIs pinned strictly to verified JWT `(tenant_id, sub)`.
  - `POST /v1/skills`, `GET /v1/skills`, `DELETE /v1/skills/{skill_id}`, `POST /v1/skills/route`, `POST /v1/context/assemble`: Phase 3C ACL-gated `SKILL.md` registry, intent router, and unified token-budgeted Context Assembler.
- **Web Debugging & Evaluation Console (`apps/web`)**:
  - Vite + React 19 + TypeScript dashboard with 7 views: Retrieval & Grounding Workbench (with KB selector), Incremental Sync & Reconcile Console, Knowledge Compiler & Ontology Graph Explorer, Golden Dataset Ablation Dashboard (`B0..B7`), Knowledge Bases Manager, Layered Memory Console, and Skills & Unified Context Assembler.

## 4. Storage Adapter Guarantees (Milvus & Neo4j)

### 4.1 MilvusVectorStore (`know_ai/retrieval/milvus_store.py`)
- **Schema**: `chunk_id` (VARCHAR primary key), `vector` (`FLOAT_VECTOR` matching embedder dim), `doc_id`, `doc_family`, `tenant_id`, `acl_scopes` (`ARRAY<VARCHAR>`), `lifecycle_status`, `version`, `section_path`, `text`, and `metadata` (JSON envelope preserving chunk metadata and `conflict_doc_ids`).
- **Index & Consistency**: `FLAT` index with `COSINE` metric and `consistency_level="Strong"` for exact read-your-writes consistency.
- **Idempotency & Governance Sync**: `upsert_chunks` deletes existing rows for each `(tenant_id, doc_id)` before upserting so shrinking or re-ingested documents leave 0 stale chunks. When `VersionGovernanceEngine` changes a sibling document's status (e.g., `v1` -> `deprecated`, or conflict pair -> `conflicted`), `KnowledgeEngine` re-syncs those sibling chunks to Milvus immediately.
- **Server-Side Filtering**: `build_milvus_filter` enforces `tenant_id == ...`, `lifecycle_status in ["active", "conflicted"]` (unless `include_deprecated=True`), and `array_contains_any(acl_scopes, ...)` in Milvus, plus Python-side `is_chunk_authorized` as defense-in-depth.

### 4.2 Neo4jGraphStore (`know_ai/compiler/neo4j_store.py`)
- **Schema**: Community-Edition-compatible single-property uniqueness constraints (`Entity.uid`, `Chunk.uid` keyed as `{tenant_id}::{id}`) plus lookup indexes on `(Entity.tenant_id, Entity.entity_id)` and `(Chunk.tenant_id, Chunk.doc_id)`.
- **Idempotent Document Graph Writes**: `upsert_doc_graph` and `delete_doc(tenant_id, doc_id)` remove prior edges attributed to `(tenant_id, doc_id)` and `DETACH DELETE` prior `:Chunk` nodes for `(tenant_id, doc_id)` before writing updated entities, typed relations (`DEPENDS_ON`, `REQUIRES`, `BELONGS_TO`, `SUPERSEDES`, `CONFLICTS_WITH`), and `:MENTIONS` links.
- **Cypher 1–2 Hop Expansion**: Queries tenant-scoped 1–2 hop neighborhoods via Cypher (`WHERE ALL(rel IN rs WHERE rel.tenant_id = $tenant_id)`), then scores entity paths and `:Chunk-[:MENTIONS]->:Entity` links with exact parity to `InMemoryGraphStore`.

## 5. ACL, Multi-Tenant & Lifecycle Governance Model

1. **Tenant Isolation (Defense in Depth)**:
   - Gateway boundary rejects `X-Tenant-ID` vs body/query `tenant_id` mismatches with HTTP 403 before contacting the engine.
   - Knowledge Engine enforces tenant and ACL scope filtering both inside Milvus/Neo4j queries and via `is_chunk_authorized(chunk, tenant_id, acl_scopes)` before fusion.
   - Cross-tenant deletes return HTTP 403 (`PermissionError`).
2. **Version Lifecycle Governance**:
   - Within each `(tenant_id, doc_family)`, expired docs (`expires_at < reference_time`) become `expired`; the highest `(semver_tuple, effective_at, doc_id)` becomes `active`; all older versions become `deprecated` with a `SUPERSEDES` graph edge.
   - Retrieval excludes `deprecated` and `expired` chunks by default (`include_deprecated=False`).
3. **Active Conflict Detection**:
   - Active docs in different `doc_family` lineages that share a `policy_topic` with conflicting policy signatures (or declare explicit `conflicts_with`) are BOTH marked `conflicted` with a `CONFLICTS_WITH` graph edge, and queries hitting them surface explicit `conflict_warnings`.

## 6. Latency Instrumentation & Golden Dataset Evaluation

- Every `QueryResponse` includes `latency_ms`: `bm25_ms`, `vector_ms`, `graph_ms`, `fusion_ms`, `rerank_ms`, `generation_ms`, `total_ms`, and `gateway_ms`.
- Golden Dataset (`data/golden_dataset_v1`, v1.0.0) retains strict `dev_regression.json` (21) / `blind_holdout.json` (14) separation and `B0`..`B3` ablation benchmarks with zero regressions from Phase 1.

## 7. Known Limitations, Risks & Rollback Plan

### Wave 2A/2B Hardening Updates
- **Cold-Restart Auto-Hydration**: On startup with persistent `milvus` / `neo4j` backends, `KnowledgeEngine.hydrate_from_stores()` reloads chunks, document metadata, BM25 inverted index, version governance, and persisted Neo4j `:OntologyTerm` aliases automatically, while Go `gateway-sync` hydrates `IndexState` from `GET /internal/documents` with bounded retry/backoff.
- **JWT Auth & Strict ACL Isolation**: Wildcard `"*"` ACL bypasses are completely eliminated across Python and Go; in `AUTH_MODE=jwt`, all `/v1/*` endpoints validate HS256 Bearer tokens, bind `tenant_id` and `acl_scopes` strictly to verified JWT claims, and enforce `admin`/`sync` RBAC on mutations.
- **Semantic Embeddings & Grounded LLM Synthesis**: Optional `intfloat/multilingual-e5-small` (384d, E5 `query:`/`passage:` prefixes, Milvus dimension safety checks) and `OpenAICompatibleSynthesizer` (Abstention Gate runs first; post-generation citation verifier rejects missing or fabricated doc citations and automatically falls back to deterministic extractive output without exposing API keys).
- **Single-Node Local Infrastructure**: `deploy/docker-compose.yml` configures single-broker KRaft Kafka, single-node Milvus Standalone, and single-node Neo4j Community with bounded memory limits for local development (not HA multi-node production).

### Rollback Plan
- **Instant Runtime Rollback to Phase 1 Offline Mode**: Unset backend env vars (or set `EVENT_BUS_BACKEND=memory`, `VECTOR_STORE_BACKEND=memory`, `GRAPH_STORE_BACKEND=memory`). All Phase 1 tests and `./scripts/test_e2e.sh` run with zero external containers.
- **Infrastructure Cleanup**: Stop and wipe local Docker volumes cleanly with `docker compose -f deploy/docker-compose.yml down -v`.
- **Branch Rollback**: All Phase 2A changes live exclusively on `feat/phase2-production-stack`; `main` remains untouched.
