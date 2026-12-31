# Know AI — Wave 2 PR #2 Baseline Lock & Phase 3A Report

**Part 1 (Wave 2 PR #2):**
- **Branch**: `feat/wave2-production-hardening` -> `main`
- **Commit SHA**: `6ebb704b13d0309c855fc127ca13d964463b2b77`
- **PR #2 URL**: `https://github.com/terrytang0905/know-ai/pull/2`
- **PR #2 State**: `OPEN`, `MERGEABLE` (NOT merged)
- **Secret & Privacy Audit**: Passed with 0 API keys/secrets, 0 personal machine paths (sanitized legacy `reports/phase2b_report.md`), and 0 ignored build/venv artifacts.

**Part 2 (Phase 3A — Multi-KB Spaces & Real Document Upload):**
- **Branch**: `feat/phase3-unified-context` (branched from `feat/wave2-production-hardening` @ `6ebb704`; all Phase 3A changes left **uncommitted** per authorization boundary)

---

## 1. Phase 3A Summary of Changes

### Python Knowledge Engine (`services/knowledge-engine`)
- **Multi-KB Space Model (`know_ai/models.py`)**:
  - Added `KnowledgeBase` (`kb_id`, `tenant_id`, `name`, `description`, `default_acl_scopes`, `source_tags`, `created_at`, `updated_at`, `status="active"`) and `normalize_kb_id()` defaulting cleanly to `"default"`.
  - Added `kb_id: str = "default"` and `source_format: str = ""` to `DocumentEnvelope`, `kb_id: str = "default"` to `CompiledChunk` and `RetrievedChunk`, and `kb_ids: list[str]` (also accepting singular `kb_id`) to `QueryRequest`.
- **Multi-Format Document Parser (`know_ai/compiler/parser.py`)**:
  - Implemented `parse_uploaded_document(filename, raw_text, format_hint=None)` supporting `.md`/`.markdown`, `.txt` (structured heading/paragraph conversion), `.csv` (converted into Markdown tables so `MarkdownStructureParser` preserves column headers on every split chunk), and `.json` (flattened into structured searchable Markdown sections/key-value blocks).
  - Rejects empty content, malformed JSON, and unsupported formats with `ValueError` (HTTP `400`).
- **Persistence, Cold-Restart Hydration & KB-Scoped Retrieval (`milvus_store.py`, `neo4j_store.py`, `ontology.py`, `vector.py`, `pipeline.py`, `engine.py`, `server.py`)**:
  - Persisted `kb_id` inside Milvus chunk metadata JSON (100% schema-compatible with existing Milvus collections) and on Neo4j `:Chunk` nodes (`c.kb_id`).
  - Persisted tenant-scoped `:KnowledgeBase` nodes in Neo4j (`knowai_kb_uid` constraint + `knowai_kb_tenant_idx` index) via `upsert_kb`, `delete_kb`, and `list_kbs` on `GraphStore` / `InMemoryGraphStore` / `Neo4jGraphStore`.
  - Updated `KnowledgeEngine.hydrate_from_stores()` to restore custom `:KnowledgeBase` spaces and per-document `kb_id` assignments across cold restarts, surfacing `hydrated_kbs` in `hydration_status()`.
  - Enforced `kb_ids` filtering across BM25, Vector (`InMemoryVectorStore` & `MilvusVectorStore`), and Graph (`GraphRetriever`).
  - Auto-provisioned `"default"` KB per tenant on demand and refused deleting `"default"` with HTTP `400`; cascade-deleted non-default KBs idempotently across BM25, Milvus, Neo4j, and KB metadata.
  - Added internal HTTP endpoints: `POST /internal/kbs`, `GET /internal/kbs`, `DELETE /internal/kbs/{kb_id}`, `GET /internal/kbs/{kb_id}/documents?status=...`, and `POST /internal/kbs/{kb_id}/documents/parse`.

### Go Gateway & Incremental Sync (`services/gateway-sync`)
- **Models & Engine Client (`internal/model/types.go`, `internal/gateway/client.go`)**:
  - Added `KBID` (`kb_id`) and `SourceFormat` (`source_format`) on `DocumentEnvelope` (default `kb_id="default"`), `KBID` on `IndexedDocumentSummary`, and `KBID`/`KBIDs` on `QueryRequest`.
  - Added `EngineKBClient` interface and `EngineHTTPError` status propagation on `HTTPEngineClient`.
- **Authenticated Multi-KB & Real Upload Endpoints (`internal/gateway/server.go`)**:
  - Enforced `AUTH_MODE=jwt|dev-header`, tenant isolation (`403` on cross-tenant), and `admin`/`sync` RBAC (`403` for reader personas) across:
    - `POST /v1/kbs`, `GET /v1/kbs`, `DELETE /v1/kbs/{kb_id}` (purging cascade-deleted doc IDs from Gateway `IndexState` and EventBus dedup cache)
    - `GET /v1/kbs/{kb_id}/documents?status=...`
    - `POST /v1/kbs/{kb_id}/documents/upload` — supports both JSON (`content` or `content_base64`) and `multipart/form-data`, validates size (4 MiB cap) & format (`.md`/`.txt`/`.csv`/`.json`), and routes through the real `EventBus` (Kafka / Memory) via `Reconciler.IngestUpsert` for idempotent dedup, DLQ protection, and `IndexState` tracking
    - `DELETE /v1/kbs/{kb_id}/documents/{doc_id}` — emits `DELETE` event via `EventBus` and updates `IndexState`
  - Added `DELETE` to CORS `Access-Control-Allow-Methods`.
- **Tests**: Added `services/gateway-sync/internal/gateway/kb_test.go` and `services/knowledge-engine/tests/test_phase3a_kb_upload.py`.

### Web Console (`apps/web`)
- Added **5. Knowledge Bases** tab (`src/components/KnowledgeBaseManager.tsx`) supporting:
  - Creating custom KB spaces, viewing live `doc_count` / `chunk_count` / lifecycle counts, and cascade-deleting non-default KBs (with RBAC read-only guard for non-admin JWT personas).
  - Uploading real `.md` / `.txt` / `.csv` / `.json` files via file picker OR inline editor with `doc_id`, `doc_family`, `version`, and `acl_scopes`.
  - Filtering KB documents by lifecycle status (`all`, `active`, `deprecated`, `conflicted`) and deleting individual documents.
- Added **Knowledge Base Scope** dropdown in `RetrievalWorkbench.tsx` (`All Knowledge Bases` or specific KB) and displayed `kb_id` badges on retrieved candidate chunks.

---

## 2. Full Verification Matrix

| # | Check | Status | Exact Command / Target | Observed Result |
|---|---|---|---|---|
| 1 | Wave 2 PR #2 verification | **PASSED** | `gh pr view 2` | `OPEN`, `MERGEABLE`, `headRefOid=6ebb704b13d0309c855fc127ca13d964463b2b77`, URL `https://github.com/terrytang0905/know-ai/pull/2` |
| 2 | Go `vet` & unit/race tests | **PASSED** | `cd services/gateway-sync && go vet ./... && go test -count=1 -v -race ./...` | All packages PASS (`internal/gateway` incl. `TestGatewayKBCrudUploadDedupRBACAndQueryPassthrough`, `internal/model`, `internal/sync`); 0 races; 1 live Kafka test skipped (`KNOWAI_LIVE_INFRA` unset) |
| 3 | Python `pytest` suite | **PASSED** | `cd services/knowledge-engine && HF_ENDPOINT=https://hf-mirror.com .venv/bin/pytest -v` | `38 passed, 1 skipped in 23.75s` (covers `test_phase3a_kb_upload.py`: CSV header-preserved chunking, TXT/JSON parsing, multi-KB isolation, cascade delete, cold-restart hydration, HTTP KB endpoints, plus all Wave 1/2A/2B suites) |
| 4 | Web Console typecheck & build | **PASSED** | `cd apps/web && pnpm run typecheck && pnpm run build` | `tsc --noEmit` 0 errors; `vite build` succeeded in `387ms` (`dist/assets/index-*.js` 281.23 kB) |
| 5 | Phase 1 offline E2E regression | **PASSED** | `./scripts/test_e2e.sh` | `ALL CROSS-SERVICE CHECKS PASSED!` (`reconcile pass2: events=0 writes=0 unchanged=21`, `total_queries=7, abstained=3, dlq=0`) |
| 6 | Live Docker stack build & health | **PASSED** | `docker compose -f deploy/docker-compose.yml --profile app up -d --build` | All 8 running containers (`etcd`, `minio`, `kafka`, `milvus`, `neo4j`, `knowledge-engine`, `gateway-sync`, `web`) healthy; `kafka-init` `Exited (0)` |
| 7 | Live Docker JWT Multi-KB, Upload, Isolation, Cold Restart & Cascade Delete | **PASSED** | Live HTTP verification against `http://127.0.0.1:4173` + `docker compose -f deploy/docker-compose.yml --profile app restart knowledge-engine gateway-sync` | Non-admin RBAC blocked with `403`; created `finance-ops`; uploaded `.csv` + `.md` via EventBus (repeat upload `dedup_skipped=1`); scoped query to `finance-ops` hit CSV facts (`15 minutes`, `35%`); scoped query to `default` had 0 leaks; after real container restart, `/healthz` reported `hydrated_index_docs=23, hydrated_docs=23, hydrated_chunks=55, hydrated_kbs=1, hydrated_ontology_terms=18` and `GET /v1/kbs` + scoped queries hit both CSV & MD docs; `DELETE /v1/kbs/default` -> `400`; cascade `DELETE /v1/kbs/finance-ops` deleted 2 docs from Milvus & Neo4j while `default` KB remained intact (`21 docs / 53 chunks`) |
| 8 | Live Headless Chrome UI E2E (All 5 Views) | **PASSED** | Real Chrome Playwright E2E against `http://127.0.0.1:4173` (`jwt` mode) | Verified View 1 (`V2 Policy` + KB-scoped query hitting `ui-finance-demo`), View 5 (`Knowledge Bases`: create KB `ui-finance-demo`, upload CSV, filter lifecycle `active`/`deprecated`/`all`, delete doc, cascade-delete KB), and Views 2/3/4 (`Sync`, `Compiler & Ontology Graph`, `Ablation B0..B7`) with **0 console errors and 0 page errors** |

---

## 3. Rollback & Branch State

- `feat/wave2-production-hardening` is committed, pushed to `origin`, and open as PR #2 (`6ebb704b13d0309c855fc127ca13d964463b2b77`).
- All Phase 3A changes remain **uncommitted** on `feat/phase3-unified-context`.
- To revert Phase 3A work cleanly without touching PR #2: `git checkout -- . && git clean -fd` and `git checkout feat/wave2-production-hardening`.
