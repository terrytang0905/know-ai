# Know AI — Wave 2B Production Hardening Report

**Branch:** `feat/wave2-production-hardening` (uncommitted, layered cleanly on top of Wave 2A)
**Scope:** Multilingual Semantic Embeddings (`intfloat/multilingual-e5-small`, 384d) + DeepSeek Flash OpenAI-Compatible Grounded LLM Synthesis & Citation Verification Guardrail + Controlled `ablation_v3` (`B0..B7`) + Web Console & Container Verification

---

## 1. Summary of Changes

### Real Semantic Embeddings (`intfloat/multilingual-e5-small`, 384-dim)
- **`services/knowledge-engine/know_ai/retrieval/vector.py`** & **`__init__.py`**:
  - Extended `Embedder` with `embed_query()`, `embed_passage()`, batched `embed_passages()`, `warmup()`, and `backend_info()`.
  - Implemented `SentenceTransformersEmbedder` driven by `EMBEDDER_BACKEND=deterministic|sentence-transformers` (default `deterministic`) and `EMBEDDING_MODEL=intfloat/multilingual-e5-small`.
  - Automatically applies E5 asymmetric prefixes (`"query: "` for queries, `"passage: "` for documents/chunks) when model name contains `e5`, enforces unit L2 normalization (`normalize_embeddings=True`), and exposes exact `dimension` (`384` for `multilingual-e5-small`, `256` for `deterministic`).
- **`services/knowledge-engine/know_ai/retrieval/milvus_store.py`** & **`know_ai/engine.py`**:
  - Wired `create_embedder_from_env()` into `KnowledgeEngine.from_env()` and `create_vector_store_from_env()`.
  - Added existing-collection dimension validation (`_verify_existing_collection_dimension()`) on `MilvusVectorStore` raising an actionable `ValueError` on mismatch, plus automatic dimension-suffixed default collection naming (`knowai_chunks_384d`) when `MILVUS_COLLECTION` is not explicitly set and `embedder.dimension != 256`.
  - Surfaced `embedder` metadata in `backend_status()` (`/healthz`, `/internal/overview`, Go `/v1/metrics`).

### DeepSeek Flash Grounded LLM Synthesis & Citation Verification Guardrail
- **`services/knowledge-engine/know_ai/generation/synthesizer.py`** & **`grounded.py`**:
  - Implemented zero-dependency stdlib `AnswerSynthesizer`, `ExtractiveSynthesizer`, and `OpenAICompatibleSynthesizer` (`urllib.request`) configured via `GENERATOR_BACKEND=extractive|openai-compatible`, `LLM_BASE_URL` (default `https://api.deepseek.com/v1`), `LLM_API_KEY` (fallback `DEEPSEEK_API_KEY`), `LLM_MODEL` (default `deepseek-flash`, verified against live DeepSeek `/models` API returning `['deepseek-flash', 'deepseek-v4-pro']`), and `LLM_TIMEOUT_SEC` (`15.0`).
  - **Strict Anti-Hallucination Guardrail Pipeline**:
    1. **Abstention Gate runs first**: abstained queries (low confidence, unauthorized ACL, unsupported identifier) trigger **0 LLM calls**.
    2. **Post-generation Citation Verifier (`verify_grounded_synthesis`)**: extracts all `[doc_id@...]` inline citations and requires `>= 1` valid citation with `100%` of cited `doc_id`s belonging to the authorized retrieved chunks.
    3. **Automatic Safe Fallback**: any missing citation, fabricated/unauthorized citation, empty output, HTTP error, or timeout falls back to the deterministic extractive answer with `generation_mode="extractive_fallback"` and sanitized `fallback_reason` (secret redaction via `sanitize_secret_text()`).
- **`services/knowledge-engine/know_ai/models.py`** & **`services/gateway-sync/internal/model/types.go`**:
  - Added `generation_mode` (`extractive`, `llm_grounded`, `extractive_fallback`), `generator_model`, and optional `fallback_reason` to `QueryResponse` across Python and Go.
  - Surfaced `generator` metadata (`backend`, `model`, `base_url`, `timeout_sec`, `api_key_configured`, `status` — never any API key) in `/healthz` and `/internal/overview`.

### Ablation v3 (`B0..B7`), Web Console, Compose & Docs
- **`services/knowledge-engine/know_ai/eval/corpus_loader.py`**, **`know_ai/eval/run_ablation.py`**, **`know_ai/server.py`**:
  - Extended `run_ablation.py` with `--include-semantic` + `--include-neural` to run all 8 controlled configurations (`B0..B7`) on frozen `corpus_v1` (21 docs) and disjoint Golden Dataset v1 (`dev_regression` n=21, `blind_holdout` n=14) and write `reports/ablation_v3.{json,md}`.
  - Updated `/internal/eval/ablations` preference order to `ablation_v3.json` -> `ablation_v2.json` -> `ablation_v1.json`.
- **`apps/web/src/`** (`types.ts`, `App.tsx`, `RetrievalWorkbench.tsx`, `AblationDashboard.tsx`):
  - Added `embedder` and `generator` top-bar badges, `generation_mode` / `generator_model` badge + fallback warning banner on query answers, and dynamic-height SVG charts + `B0..B7` table & language breakdown in `AblationDashboard`.
- **`deploy/docker-compose.yml`**, **`deploy/.env.example`**, **`README.md`**, **`docs/ARCHITECTURE.md`**:
  - Wired `EMBEDDER_BACKEND`, `EMBEDDING_MODEL`, `GENERATOR_BACKEND`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`, `DEEPSEEK_API_KEY`, and `LLM_TIMEOUT_SEC` with zero-key safe offline defaults (`deterministic` + `extractive`).
- **Tests**: Added `services/knowledge-engine/tests/test_wave2b_semantic_and_llm.py`.

---

## 2. Controlled Ablation v3 Results (`B0..B7`)

Full artifacts: `reports/ablation_v3.json` and `reports/ablation_v3.md` (frozen `corpus_v1` 21 docs / 53 chunks, disjoint `dev_regression` n=21 and `blind_holdout` n=14).

### `dev_regression` (Total=21, Answerable=15, Abstain/ACL=6)
| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0_vector_only` | 1.0000 | 0.9333 | 0.0000 | 0.4286 | 0.6667 | 0 | 0.995 | 1.117 |
| `B1_hybrid_bm25_vector` | 1.0000 | 0.9333 | 0.0000 | 0.4286 | 0.7333 | 0 | 1.096 | 1.262 |
| `B2_hybrid_bm25_vector_graph` | 1.0000 | 0.8667 | 0.0000 | 0.4286 | 0.6667 | 0 | 1.371 | 2.815 |
| `B3_full_veknow_deterministic` | 1.0000 | 0.9556 | 1.0000 | 0.0000 | 0.8667 | 0 | 2.479 | 4.179 |
| `B4_full_veknow_neural_cross_encoder` | 1.0000 | 0.9333 | 1.0000 | 0.0000 | 0.8000 | 0 | 115.890 | 187.964 |
| `B5_semantic_e5_vector_only` | 0.9333 | 0.8333 | 0.0000 | 0.4762 | 0.6667 | 0 | 8.119 | 9.331 |
| `B6_full_veknow_semantic_e5_hybrid` | 0.9333 | 0.9500 | 1.0000 | 0.0476 | 0.8000 | 0 | 10.132 | 12.564 |
| `B7_full_veknow_semantic_e5_neural_ce` | 1.0000 | 0.9333 | 1.0000 | 0.0000 | 0.8000 | 0 | 140.392 | 164.392 |

### `blind_holdout` (Total=14, Answerable=10, Abstain/ACL=4)
| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0_vector_only` | 0.9000 | 0.8500 | 0.0000 | 0.4286 | 0.8000 | 0 | 0.960 | 8.231 |
| `B1_hybrid_bm25_vector` | 1.0000 | 1.0000 | 0.0000 | 0.4286 | 0.7000 | 0 | 1.070 | 1.191 |
| `B2_hybrid_bm25_vector_graph` | 1.0000 | 0.9500 | 0.0000 | 0.4286 | 0.6000 | 0 | 1.436 | 2.665 |
| `B3_full_veknow_deterministic` | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.8000 | 0 | 2.624 | 3.917 |
| `B4_full_veknow_neural_cross_encoder` | 0.9000 | 0.8500 | 1.0000 | 0.0000 | 0.7000 | 0 | 111.214 | 134.977 |
| `B5_semantic_e5_vector_only` | 1.0000 | 0.9000 | 0.0000 | 0.4286 | 0.7000 | 0 | 7.551 | 8.676 |
| `B6_full_veknow_semantic_e5_hybrid` | 1.0000 | 0.9000 | 1.0000 | 0.0000 | 0.8000 | 0 | 9.344 | 11.471 |
| `B7_full_veknow_semantic_e5_neural_ce` | 0.9000 | 0.8333 | 1.0000 | 0.0000 | 0.7000 | 0 | 127.990 | 139.521 |

### Honest `english` vs `cjk_or_bilingual` Analysis
- **Pure-vector generalization on `blind_holdout` (`B5` vs `B0`)**: Switching pure vector retrieval from deterministic concept-hash (`B0`) to `intfloat/multilingual-e5-small` (`B5`) lifted `blind_holdout` Recall@3 from **0.9000 -> 1.0000** and MRR@5 from **0.8500 -> 0.9000**, specifically lifting `cjk_or_bilingual` pure-vector Recall@3 from **0.5000 -> 1.0000** and MRR@5 from **0.5000 -> 0.7500** at ~8ms P50 latency.
- **Full hybrid (`B6`) vs neural CE (`B4`/`B7`)**:
  - On `english`, `B3`, `B4`, `B6`, and `B7` all achieve **1.0000 Recall@3**, **1.0000 Abstention Accuracy**, **0.0000 Hallucination Rate**, and **0 ACL leaks** on both splits (`B6` matches `B3`'s `1.0000` Citation Support on `blind_holdout` English and `0.9231` on `dev_regression` English at `~9-10ms` P50 vs `~111-140ms` for neural CE).
  - On `cjk_or_bilingual` (n=2 per split), `cross-encoder/ms-marco-MiniLM-L-6-v2` (an English-trained MS MARCO reranker) degrades CJK MRR@5 (`B4`: 0.2500, `B7`: 0.1666 on `blind_holdout`), whereas `B6` (E5 384d + BM25 + Graph + deterministic cross-feature reranker) achieves **1.0000 Recall@3**, **0.7500 MRR@5**, and **0.0000 Hallucination** on `blind_holdout` CJK.
  - On `dev_regression` CJK, `B5`/`B6` had 1 cross-lingual multi-hop query miss in top-3 (`0.5000` Recall@3), while `B7` recovered `1.0000` Recall@3 / `0.0000` Hallucination. In production with bilingual corpora, pairing `multilingual-e5-small` (`B6`) with a multilingual reranker (e.g. `BAAI/bge-reranker-v2-m3`) is the clearest next step over English-only `ms-marco-MiniLM-L-6-v2`.

---

## 3. Authorized Live DeepSeek Flash Verification (3 Queries)

- **Endpoint & Model Discovery**: `GET https://api.deepseek.com/models` -> `HTTP 200`, available models: `['deepseek-flash', 'deepseek-v4-pro']` (API key read solely from local environment in subshell; never logged or written to disk).
- **Result (`GENERATOR_BACKEND=openai-compatible`, `LLM_MODEL=deepseek-flash`)**: **PASSED**
  1. **English V2 Policy Query** (`How many days must production audit logs be retained under the current Data Retention Policy?`):
     - `abstained=False`, `generation_mode="llm_grounded"`, `generator_model="deepseek-flash"`, `fallback_reason=None`, `generation_ms=756.81ms`
     - Verified inline citation: `[pol-data-retention-v2@v2.0 §Enterprise Data Retention Policy (KAI-POL-001) > Audit Log Retention]` with exact `365 days` fact.
  2. **Chinese Multi-Hop HSM Query** (`订单网关通过令牌库间接依赖的硬件安全模块仲裁要求是什么？`):
     - `abstained=False`, `generation_mode="llm_grounded"`, `generator_model="deepseek-flash"`, `fallback_reason=None`, `generation_ms=1944.27ms`
     - Verified inline citations: `['arch-order-gateway', 'arch-token-vault']`; accurately stated the 2-hop dependency path (`OrderGateway -> TokenVault -> HSMCluster`) in Chinese and faithfully refused to hallucinate quorum numbers absent from the retrieved excerpts.
  3. **Unanswerable Query** (`How do I fix ERR_QUANTUM_777 in the satellite cafeteria?`):
     - `abstained=True`, `abstention_reason="unsupported_identifier"`, `generation_mode="extractive"`, **`llm_calls_delta=0`** (Abstention Gate blocked external LLM call completely).

---

## 4. Full Regression & Container Verification Matrix

| Check | Command | Status | Observed Output Summary |
|---|---|---|---|
| Go vet + race tests | `cd services/gateway-sync && go vet ./... && go test -count=1 -v -race ./...` | **PASSED** | All packages (`internal/gateway`, `internal/model`, `internal/sync`) PASS with `-race`; 1 opt-in live Kafka test skipped. |
| Python unit tests | `cd services/knowledge-engine && HF_ENDPOINT=https://hf-mirror.com .venv/bin/pytest -v` | **PASSED** | `35 passed, 1 skipped` (includes Wave 2A hydration/ACL + Wave 2B E5 prefixing, Milvus dim mismatch check, real `multilingual-e5-small` inference, mock OpenAI-compatible citation verification/fallback/timeout/abstention/secret-redaction tests). |
| Web typecheck & build | `cd apps/web && pnpm run typecheck && pnpm run build` | **PASSED** | `tsc --noEmit` 0 errors; `vite build` clean in 384ms. |
| Phase 1 offline E2E | `./scripts/test_e2e.sh` | **PASSED** | All cross-service Phase 1 checks passed (`events=0 writes=0 unchanged=21`, V2 policy, conflict warning, ACL abstention, cross-tenant 403, delete propagation, `dlq=0`). |
| Containerized stack build & health | `docker compose -f deploy/docker-compose.yml --profile app up -d --build` | **PASSED** | All 8 running containers (`etcd`, `minio`, `kafka`, `milvus`, `neo4j`, `knowledge-engine`, `gateway-sync`, `web`) `healthy`; `kafka-init` `Exited (0)`. `/healthz` reports `auth_mode=jwt`, `embedder=deterministic`, `generator=extractive`, `hydrated_index_docs=21`, `engine_hydration={21 docs, 53 chunks, 18 ontology terms}`. |
| Live Headless Chrome UI E2E (`http://127.0.0.1:4173`) | Real Chrome Playwright check across all 4 views in `jwt` mode | **PASSED** | Verified top-bar `embedder`/`generator`/`auth` badges, View 1 `generation_mode` badge + persona ACL switching (`admin`/`engineering`/`executive`), View 2 RBAC notice + `admin` double reconcile (`events=0, writes=0`), View 3 hydration badges (`21/53/18`), and View 4 `ablation_v3.json` rendering all 8 rows `B0..B7` across `dev_regression` and `blind_holdout` with **0 console errors and 0 page errors**. |

---

## 5. Rollback & Activation Guide

- **Safe offline defaults** (zero external downloads or API keys):
  `EMBEDDER_BACKEND=deterministic`, `GENERATOR_BACKEND=extractive`, `RERANKER_BACKEND=deterministic`, `AUTH_MODE=dev-header`.
- **Enable Multilingual E5 + DeepSeek Flash in Compose**:
  1. Set `KNOW_AI_EXTRAS=infra,rerank`, `EMBEDDER_BACKEND=sentence-transformers`, `EMBEDDING_MODEL=intfloat/multilingual-e5-small`, `MILVUS_COLLECTION=knowai_chunks_384d`.
  2. Set `GENERATOR_BACKEND=openai-compatible`, `LLM_BASE_URL=https://api.deepseek.com/v1`, `LLM_MODEL=deepseek-flash`, and provide `DEEPSEEK_API_KEY` (or `LLM_API_KEY`) via local `deploy/.env` (gitignored).
  3. Run `docker compose -f deploy/docker-compose.yml --profile app up -d --build`.
- **Instant rollback**: Revert env vars back to `EMBEDDER_BACKEND=deterministic` and `GENERATOR_BACKEND=extractive` (or reset branch to `main` @ `fe6d515`).
