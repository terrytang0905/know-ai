# Know AI — Phase 3B Report: Layered Agent Memory Engine, Cold-Restart Persistence, Benchmark & Web Console

- **Branch**: `feat/phase3-unified-context` (layered cleanly on top of Phase 3A; all changes remain **uncommitted** ready for Phase 3C)
- **Status**: **ALL PHASE 3B DELIVERABLES IMPLEMENTED & VERIFIED** (Python Layered Memory Engine, dedicated Milvus `knowai_memories` + Neo4j `:Memory` cold-restart persistence, Go Gateway Memory APIs with strict JWT `sub` isolation, `memory_eval_v1` offline benchmark, Web Console `6. Memory` tab, live Docker cold-restart proof, and 6-view headless Chrome UI E2E with 0 errors)

---

## 1. Summary of Changes

### Python Layered Agent Memory Engine (`services/knowledge-engine/know_ai/memory/`)
- **Data Model (`know_ai/memory/models.py`)**:
  - Implemented `MemoryItem` (`memory_id`, `tenant_id`, `user_id`, `agent_id`, `session_id`, `memory_type` in `episodic|semantic|profile`, `memory_key`, `content`, `summary`, `content_hash` SHA-256 of normalized content, `importance` in `[0.0, 1.0]`, `ttl_seconds`, `expires_at`, `status` in `active|superseded|expired|forgotten`, `superseded_by`, `created_at`, `updated_at`, `metadata`) and `MemorySearchHit` (per-component score breakdown: `lexical_score`, `vector_score`, `recency_score`, `importance_score`, `final_score`).
- **Dedicated Vector Persistence (`know_ai/memory/store.py`)**:
  - Implemented `MemoryVectorStore`, `InMemoryMemoryVectorStore`, and `MilvusMemoryVectorStore` backed by a dedicated Milvus collection (`knowai_memories` / `knowai_memories_384d` when `embedder.dimension != 256`, configurable via `MILVUS_MEMORY_COLLECTION`), strictly isolated from the KB chunk collection (`knowai_chunks`).
  - Enforces `(tenant_id, user_id)` and `status == "active"` filter predicates at the Milvus query boundary, dimension safety checks, and paginated `list_all_memories()` hydration.
- **Neo4j `:Memory` Persistence (`know_ai/compiler/ontology.py`, `know_ai/compiler/neo4j_store.py`)**:
  - Added `knowai_memory_uid` uniqueness constraint and `knowai_memory_tenant_user_idx` index, `upsert_memory()`, `link_memory_supersedes()` (`(:Memory)-[:SUPERSEDES]->(:Memory)`), `delete_memory()`, and `list_memories()`.
- **Memory Engine (`know_ai/memory/engine.py`)**:
  - **Idempotent Dedup (`write_memory`)**: active memories with matching `(tenant_id, user_id, memory_type, content_hash)` return `deduplicated=True` with 0 duplicate writes.
  - **Preference / Fact Superseding (`write_memory`)**: writing a new value for an existing active `memory_key` marks the prior record `status="superseded"`, sets `superseded_by`, persists updates to Milvus & Neo4j, and links `:SUPERSEDES`.
  - **Hybrid Retrieval + Time Decay (`search_memories`)**: strictly enforces `(tenant_id, user_id)`, excludes `superseded`/`expired`/`forgotten` items by default, and blends BM25/token overlap (`0.45`), dense vector cosine (`0.35`), exponential recency decay (`0.10`), and `importance` (`0.10`).
  - **Consolidation (`consolidate_memories`)**: marks TTL-elapsed memories `expired`, deduplicates redundant active items, and idempotently rolls up older episodic session records into concise `semantic` summaries.
  - **Explicit Forgetting (`forget_memory`)**: strictly verifies `(tenant_id, user_id)` ownership (raising `PermissionError` -> HTTP `403` on mismatch) and purges the record from RAM, Milvus `knowai_memories`, and Neo4j `:Memory`.
- **Cold-Restart Hydration & Internal APIs (`know_ai/engine.py`, `know_ai/server.py`)**:
  - Wired `MemoryEngine` into `KnowledgeEngine` and `hydrate_from_stores()`, surfacing `hydrated_memories` in `/healthz`, `/internal/stats`, and `/internal/overview`, plus `memory_store` in `backends`.
  - Added internal HTTP endpoints: `POST /internal/memories`, `GET /internal/memories`, `POST /internal/memories/search`, `POST /internal/memories/consolidate`, and `DELETE /internal/memories/{memory_id}`.

### Go Gateway Memory Endpoints & JWT `sub` Isolation (`services/gateway-sync`)
- **JWT Principal & `sub` Claims (`internal/gateway/auth.go`)**:
  - Updated demo personas to distinct `sub` identities (`admin@acme-corp`, `executive@acme-corp`, `security@acme-corp`, `engineering@acme-corp`, `support@acme-corp`, `user@other-tenant`), added `VerifiedPrincipal`, and surfaced `sub` + `principal` on `POST /v1/auth/dev-token`.
- **Memory Endpoints (`internal/gateway/client.go`, `internal/gateway/server.go`)**:
  - Exposed `POST /v1/memories`, `GET /v1/memories`, `POST /v1/memories/search`, `POST /v1/memories/consolidate`, and `DELETE /v1/memories/{memory_id}`.
  - Enforced `AUTH_MODE=jwt|dev-header`, strict tenant isolation (`403`), and strict user isolation (`jwt` mode pins every caller to their verified JWT `sub` and returns HTTP `403` on any `user_id` or `X-User-ID` mismatch or cross-user delete attempt; `dev-header` mode accepts `X-User-ID` or body/query `user_id`).
  - Added `X-User-ID` forwarding in `apps/web/nginx.conf` and CORS headers.
- **Tests**: Added `services/gateway-sync/internal/gateway/memory_test.go` and `services/knowledge-engine/tests/test_phase3b_memory.py`.

### Offline Evaluation Benchmark (`data/memory_eval_v1.json`, `know_ai/eval/run_memory_eval.py`)
- Authored versioned `data/memory_eval_v1.json` (`v1.0.0`, 19 memories across 4 users & 2 tenants) and CLI runner generating `reports/memory_eval_v1.json` and `reports/memory_eval_v1.md`:
  - **Cross-User Isolation Leak Rate**: **`0.0000`** (`0 / 5`)
  - **Repeat-Write Duplicate Rate**: **`0.0000`** (`0 / 4`)
  - **Preference Superseding Accuracy**: **`1.0000`** (`4 / 4`)
  - **TTL Expiration Accuracy**: **`1.0000`** (`3 / 3`)
  - **Explicit Forgetting Accuracy**: **`1.0000`** (`2 / 2`)
  - **Memory Retrieval Recall@3 / MRR@5**: **`1.0000` / `1.0000`** (`10 / 10` across `episodic`, `semantic`, `profile`)
  - **Search Latency P50 / P95**: **`0.290 ms` / `0.412 ms`**

### Web Console (`apps/web`)
- Added **6. Memory** tab (`apps/web/src/components/MemoryConsole.tsx`) displaying the verified JWT `user_id` (`sub`) & `tenant_id`, layered memory write form (`episodic`/`semantic`/`profile`, `memory_key`, `importance`, `ttl_seconds`, `session_id`), instant dedup/superseding banners, live hybrid memory search with score breakdown (`lexical`/`vector`/`recency`/`importance`/`final`), one-click **Consolidate**, filterable status/type table, and per-item **Forget**.
- Surfaced active `user: <sub >` badge in `App.tsx` top JWT bar and derived tenant/user synchronously from verified JWT claims on persona switch to prevent stale-header flashes.

---

## 2. Full Verification Matrix

| # | Check | Status | Exact Command / Target | Observed Result |
|---|---|---|---|---|
| 1 | Go `vet` & unit/race tests | **PASSED** | `cd services/gateway-sync && go vet ./... && go test -count=1 -v -race ./...` | All packages PASS (`internal/gateway` incl. `TestGatewayMemoryCRUDIsolationRBACAndConcurrency`, `internal/model`, `internal/sync`); 0 vet issues, 0 races |
| 2 | Python `pytest` suite | **PASSED** | `cd services/knowledge-engine && HF_ENDPOINT=https://hf-mirror.com .venv/bin/pytest -v` | `41 passed, 1 skipped in 31.10s` (includes `test_phase3b_memory.py` + `test_phase3a_kb_upload.py` + all Wave 1/2A/2B suites) |
| 3 | Memory evaluation benchmark | **PASSED** | `cd services/knowledge-engine && PYTHONPATH=. .venv/bin/python -m know_ai.eval.run_memory_eval` | Generated `reports/memory_eval_v1.{json,md}`: `leak_rate=0.0000, dup_rate=0.0000, superseding=1.0000, ttl=1.0000, forget=1.0000, recall@3=1.0000, mrr@5=1.0000, p50=0.290ms, p95=0.412ms` |
| 4 | Web Console typecheck & build | **PASSED** | `cd apps/web && pnpm run typecheck && pnpm run build` | `tsc --noEmit` 0 errors; `vite build` succeeded in `372ms` (`dist/assets/index-*.js` 293.99 kB) |
| 5 | Phase 1 offline E2E regression | **PASSED** | `./scripts/test_e2e.sh` | `ALL CROSS-SERVICE CHECKS PASSED!` (`reconcile pass2: events=0 writes=0 unchanged=21`, `total_queries=7, abstained=3, dlq=0`) |
| 6 | Live Docker stack build & health | **PASSED** | `docker compose -f deploy/docker-compose.yml --profile app up -d --build` | All 8 running containers healthy; `/healthz` reports `memory_store.collection="knowai_memories"`, `auth_mode="jwt"` |
| 7 | Live Docker JWT Memory Isolation, Superseding, Cold Restart & Forgetting | **PASSED** | Live HTTP verification against `http://127.0.0.1:4173` + `docker compose -f deploy/docker-compose.yml --profile app restart knowledge-engine gateway-sync` | As `engineering@acme-corp`: wrote `report_tz="UTC"`, superseded with `"Asia/Shanghai"`, repeat write `deduplicated=True`, search returned v2 only; as `executive@acme-corp`: search returned 0 hits, spoof `user_id` -> `403`, `DELETE` engineering memory -> `403`; after real container cold restart: `/healthz` reported `hydrated_memories=2` and `engineering` search still returned `"Asia/Shanghai"`; explicit forget yielded 0 hits and `default` KB remained untouched (`21 docs / 53 chunks`) |
| 8 | Live Headless Chrome UI E2E (All 6 Views) | **PASSED** | Real Chrome Playwright E2E against `http://127.0.0.1:4173` (`jwt` mode) | Verified View 6 (`Memory`: write, supersede, search, consolidate, persona switch to `executive` showing 0 engineering memories, switch back & forget cleanup) + Views 1–5 (`Workbench`, `Sync`, `Compiler & Graph`, `Ablation`, `Knowledge Bases`) with **0 console errors and 0 page errors** |

---

## 3. Rollback & Branch State

- All Phase 3A + Phase 3B changes remain **uncommitted** on branch `feat/phase3-unified-context` (base `6ebb704b13d0309c855fc127ca13d964463b2b77`).
- Memory vectors and nodes are strictly isolated in Milvus collection `knowai_memories` and Neo4j `:Memory` nodes, leaving `knowai_chunks` (`21 docs / 53 chunks`) and `ablation_v3` untouched.
