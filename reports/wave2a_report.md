# Know AI — Wave 2A Production Hardening Report

**Branch:** `feat/wave2-production-hardening` (branched from `main` @ `fe6d515`, uncommitted for Wave 2B continuation)
**Scope:** Cold-Restart Auto-Hydration (P0-3) + HS256 JWT Authentication & Strict ACL Hardening (P0-1 / P1-6) + Web Console JWT Integration

---

## 1. Summary of Changes

### Cold-Restart Auto-Hydration & Persistent Delete/Ontology (Fixes P0-3)
- **`services/knowledge-engine/know_ai/models.py`** & **`know_ai/compiler/parser.py`**: Added `source` field to `CompiledChunk` and preserved `DocumentEnvelope.source` during Markdown structure compilation.
- **`services/knowledge-engine/know_ai/retrieval/vector.py`**: Added `list_all_chunks()` to `VectorStore` and `InMemoryVectorStore`; removed wildcard `"*"` ACL bypass from `InMemoryVectorStore.search()`.
- **`services/knowledge-engine/know_ai/retrieval/milvus_store.py`**:
  - Persisted full reconstruction metadata (`chunk_type`, `effective_at`, `expires_at`, `content_hash`, `entities`, `conflict_doc_ids`, `raw_acl_scopes`, `source`, `title`, `updated_at`, `metadata`) in `metadata` JSON and restored it in `_record_to_chunk()`.
  - Added paginated `list_all_chunks(batch_size=1000)` on `MilvusVectorStore`.
  - Removed wildcard `"*"` ACL bypass from `build_milvus_filter()`.
- **`services/knowledge-engine/know_ai/compiler/ontology.py`** & **`know_ai/compiler/neo4j_store.py`**:
  - Added `upsert_ontology_terms()` and `load_ontology_terms()` to `GraphStore`, `InMemoryGraphStore`, and `Neo4jGraphStore`.
  - Persisted tenant-scoped `:OntologyTerm` nodes (with uniqueness constraint `knowai_ontology_term_uid` and index `knowai_ontology_term_tenant_idx`) in Neo4j alongside `:Entity` nodes so Chinese/bilingual alias expansion survives container restart.
- **`services/knowledge-engine/know_ai/engine.py`** & **`know_ai/server.py`**:
  - Implemented `KnowledgeEngine.hydrate_from_stores()` and invoked it automatically from `KnowledgeEngine.from_env()` whenever persistent backends (`milvus` and/or `neo4j`) are configured, rebuilding `_docs`, `_chunks`, `_doc_chunk_ids`, `bm25`, `governance`, and ontology aliases.
  - Hardened `delete_document(doc_id, tenant_id=...)` so even when a doc is absent from in-memory `_docs`, tenant-scoped idempotent deletion executes against `vector_store.delete_doc` and `graph_store.delete_doc` without phantom `not_found`.
  - Surfaced `hydrated_docs`, `hydrated_chunks`, `hydrated_ontology_terms`, and `hydration` counters in `/healthz`, `/internal/stats`, and `/internal/overview`.
- **`services/gateway-sync/internal/model/types.go`**, **`internal/gateway/client.go`**, **`internal/sync/reconciler.go`**, **`cmd/gateway/main.go`**:
  - Added `IndexedDocumentSummary`, `HTTPEngineClient.ListDocuments()` (`GET /internal/documents`), `IndexState.Seed()` (tracking `tenant_id`, `doc_id`, `content_hash`, `version`), and `HydrateIndexState()` with bounded retry/backoff on gateway startup.

### JWT Authentication & Strict ACL Hardening (Fixes P0-1 & P1-6)
- **`services/knowledge-engine/know_ai/retrieval/pipeline.py`**: Eliminated wildcard `"*"` privilege escalation from `is_chunk_authorized()`.
- **`services/gateway-sync/internal/gateway/auth.go`**: Pure Go stdlib HS256 JWT signing & verification (`crypto/hmac`, `crypto/sha256`, `encoding/base64`) validating `alg=HS256`, constant-time signature, `exp`, `nbf`, `iss`, and `tenant_id`, stripping `"*"` from `acl_scopes`, and supporting `AUTH_MODE=dev-header|jwt`, `ENABLE_DEV_AUTH_TOKEN`, `ENABLE_DEV_SAMPLES`, and 6 demo personas (`admin`, `executive`, `security`, `engineering`, `support`, `other-tenant`).
- **`services/gateway-sync/internal/gateway/server.go`** & **`deploy/docker-compose.yml`**:
  - Enforced Bearer JWT on all `/v1/*` routes in `jwt` mode (401 on missing/tampered/expired/wrong-issuer tokens).
  - Enforced strict tenant binding (403 on `X-Tenant-ID` or body/query `tenant_id` mismatch) and ignored caller-supplied `acl_scopes` in `jwt` mode (overwriting exclusively with verified JWT `acl_scopes`).
  - Required `admin` or `sync` role for `/v1/ingest`, `/v1/sync/reconcile`, and `/v1/ontology`; gated `/v1/corpus/samples` behind `ENABLE_DEV_SAMPLES` + `admin` role in `jwt` mode; gated `POST /v1/auth/dev-token` behind `ENABLE_DEV_AUTH_TOKEN`.
  - Surfaced `auth_mode`, `dev_auth_enabled`, `dev_samples_enabled`, `hydrated_index_docs`, and `engine_hydration` in `GET /healthz`.
  - Configured `deploy/docker-compose.yml` defaults (`AUTH_MODE=${AUTH_MODE:-jwt}`, `JWT_SECRET`, `JWT_ISSUER`, `ENABLE_DEV_AUTH_TOKEN`, `ENABLE_DEV_SAMPLES`).

### Web Console JWT Integration (`apps/web`)
- **`apps/web/nginx.conf`**: Forwarded `Authorization` header (`proxy_set_header Authorization $http_authorization;`) to `gateway-sync`.
- **`apps/web/src/api.ts`**, **`types.ts`**, **`App.tsx`**, **`styles.css`**, **`components/RetrievalWorkbench.tsx`**, **`components/SyncConsole.tsx`**, **`components/CompilerGraphExplorer.tsx`**:
  - Auto-detected `auth_mode` from `/healthz`, auto-minted `admin` demo token when `dev_auth_enabled=true`, and added top-bar Persona / custom Bearer Token switcher.
  - Sent `Authorization: Bearer <token>` on `/v1/*` requests, displayed verified JWT claims (`tenant_id`, `acl_scopes`, `roles`) as server-enforced read-only fields in `RetrievalWorkbench`, handled RBAC cleanly in `SyncConsole`, and synced tenant + hydration badges in `CompilerGraphExplorer`.

### Tests Added / Updated
- Added `services/knowledge-engine/tests/test_wave2a_hydration_and_acl.py`
- Added `services/gateway-sync/internal/gateway/auth_test.go`
- Added `services/gateway-sync/internal/sync/hydration_test.go`
- Updated `services/knowledge-engine/tests/test_production_adapters.py` and `tests/test_wave1_hardening.py`

---

## 2. Verification Results

| Check | Command | Status | Observed Output Summary |
|---|---|---|---|
| Go vet + race tests | `cd services/gateway-sync && go vet ./... && go test -count=1 -v -race ./...` | **PASSED** | All packages (`internal/gateway`, `internal/model`, `internal/sync`) PASS with `-race`; 1 opt-in live Kafka test skipped (`KNOWAI_LIVE_INFRA` unset). |
| Python unit tests | `cd services/knowledge-engine && HF_ENDPOINT=https://hf-mirror.com .venv/bin/pytest -v` | **PASSED** | `31 passed, 1 skipped in 13.34s` (includes cold-restart hydration, Neo4j ontology persistence, persistent delete, wildcard `"*"` ACL regression, and real neural cross-encoder inference). |
| Web typecheck & build | `cd apps/web && pnpm run typecheck && pnpm run build` | **PASSED** | `tsc --noEmit` 0 errors; `vite build` built `dist/` cleanly in 382ms. |
| Phase 1 offline E2E | `./scripts/test_e2e.sh` | **PASSED** | All cross-service checks passed in `dev-header` / `memory` mode (`events=0 writes=0 unchanged=21`, V2 policy cited, conflict warning, ACL abstention, cross-tenant 403, delete propagation, `dlq=0`). |
| Containerized stack build & health | `docker compose -f deploy/docker-compose.yml --profile app up -d --build` | **PASSED** | All 8 running services (`etcd`, `minio`, `kafka`, `milvus`, `neo4j`, `knowledge-engine`, `gateway-sync`, `web`) reached `healthy`; `kafka-init` `Exited (0)`. |
| Live JWT Security E2E (`http://127.0.0.1:4173`) | Live HTTP verification against Nginx -> Go Gateway -> Python Engine | **PASSED** | Unauth query -> `401`; tampered JWT -> `401`; `engineering` JWT + forged `acl_scopes=["*"]` on Project Horizon -> `abstained=True`, 0 leak of `145M`; `engineering` `/v1/ingest` -> `403`; `other-tenant` JWT + `X-Tenant-ID: acme-corp` -> `403`; `executive` JWT on Project Horizon -> `abstained=False`, cites `sec-exec-ma-brief`. |
| Live Cold-Restart Persistence (`http://127.0.0.1:4173`) | `docker compose -f deploy/docker-compose.yml --profile app restart knowledge-engine gateway-sync` | **PASSED** | Without re-ingesting or re-registering ontology: `/v1/corpus/overview` returned `documents=21, chunks=53, hydrated_docs=21, hydrated_chunks=53, hydrated_ontology_terms=18`; V2 policy query returned `abstained=False` with `['bm25', 'vector']`; Chinese alias multi-hop query (`订单网关通过令牌库间接依赖的硬件安全模块仲裁要求是什么？`) returned `abstained=False` (`conf=0.4966`) with Neo4j 2-hop paths; `/v1/sync/reconcile` returned `events_emitted=0, writes_applied=0, unchanged_count=21`; post-restart temp doc delete removed doc cleanly (`abstained=True`, final `21 docs / 53 chunks`). |
| Live Headless Chrome UI E2E (`http://127.0.0.1:4173`) | Playwright real Chrome against containerized Web Console in `jwt` mode | **PASSED** | Bootstrapped in `jwt` mode as `admin`; verified all 4 tabs (Retrieval Workbench with `admin` / `engineering` abstention / `executive` citation, Sync Console non-admin RBAC notice & `admin` double reconcile, Compiler & Ontology Graph with hydration badges & 23 nodes / 24 edges, Ablation Dashboard B0..B4 dev & holdout) with **0 console errors and 0 page errors**. |

---

## 3. Container Restart Log Evidence

```text
[know_ai] Cold-restart hydration complete: docs=21 chunks=53 ontology_terms=18
KNOW_AI_ENGINE_READY http://0.0.0.0:8001

2026/12/31 07:42:49 startup IndexState hydration seeded 21 persisted documents
KNOW_AI_GATEWAY_READY http://[::]:8080
```

---

## 4. Rollback & Production Hardening Notes

- **Rollback to Phase 1/2 baseline (`main` @ `fe6d515`)**:
  ```bash
  git checkout -- .
  git clean -fd services/knowledge-engine/tests/test_wave2a_hydration_and_acl.py \
    services/gateway-sync/internal/gateway/auth.go \
    services/gateway-sync/internal/gateway/auth_test.go \
    services/gateway-sync/internal/sync/hydration_test.go \
    reports/wave2a_report.md
  git checkout main
  docker compose -f deploy/docker-compose.yml --profile app up -d --build
  ```
- **Temporary fallback to legacy header auth without code rollback**:
  Set `AUTH_MODE=dev-header` in the deployment environment for `gateway-sync`.
- **Production deployment checklist**:
  1. Override `JWT_SECRET` with a high-entropy secret managed via secret store.
  2. Set `ENABLE_DEV_AUTH_TOKEN=false` and `ENABLE_DEV_SAMPLES=false`.
  3. Issue short-lived HS256 tokens from your enterprise IdP / auth service with explicit `tenant_id`, `acl_scopes`, and `roles` claims.
