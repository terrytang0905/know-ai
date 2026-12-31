# Know AI — Phase 2B Deliverable & Verification Report

- **Branch**: `feat/phase2-production-stack` (in `<repo-root>`)
- **Status**: **ALL PHASE 2B DELIVERABLES IMPLEMENTED & VERIFIED** (neural Cross-Encoder `B0..B4` ablation, backend console APIs, 4-view React/Vite Web Console, real Chrome E2E with 6 verified screenshots, and full offline + live Kafka/Milvus/Neo4j regression suites)

---

## 1. What Was Built in Phase 2B

1. **Real Neural Cross-Encoder (`cross-encoder/ms-marco-MiniLM-L-6-v2`) & `B0..B4` Controlled Ablation**:
   - Installed `sentence-transformers==6.3.0` and `torch==2.16.0` exclusively into `services/knowledge-engine/.venv` using `uv` (leaving global `~/.local/native-python` untouched).
   - Wired `RERANKER_BACKEND=deterministic|cross-encoder` and `CROSS_ENCODER_MODEL=cross-encoder/ms-marco-MiniLM-L-6-v2` in `know_ai/retrieval/reranker.py`, `know_ai/engine.py`, and `know_ai/server.py`, surfacing active reranker backend & model metadata in `/healthz`, `/internal/overview`, and Go `/v1/metrics`.
   - Added numerically stable `sigmoid_logit` normalization into `(0, 1)` while preserving the `-0.18` version-governance penalty on deprecated/expired chunks and the principled Abstention Gate.
   - Extended `know_ai/eval/run_ablation.py` with `--include-neural` to evaluate 5 controlled configurations (`B0`..`B4`) on the frozen Golden Dataset v1 (`dev_regression` n=21, `blind_holdout` n=14) with an honest `english` vs `cjk_or_bilingual` breakdown, generating `reports/ablation_v2.json` and `reports/ablation_v2.md`.
2. **Backend Console APIs (`services/gateway-sync` + `services/knowledge-engine`)**:
   - Added top-level per-query retrieval toggles (`enable_bm25`, `enable_vector`, `enable_graph`, `enable_rerank`, `include_deprecated`) on `POST /v1/query` & `POST /internal/query` with full backward compatibility.
   - Added `GET /internal/eval/ablations` -> `GET /v1/eval/ablations` serving real `reports/ablation_v2.json` (fallback `ablation_v1.json`) and `GET /internal/corpus/samples` -> `GET /v1/corpus/samples` + `POST /internal/ontology` for interactive sync console seeding/reconcile/delete flows.
   - Added strict localhost-only CORS headers (`http://localhost:*`, `http://127.0.0.1:*`) on Go Gateway without relaxing `X-Tenant-ID` / ACL enforcement, plus Vite dev/preview proxy in `apps/web/vite.config.ts`.
3. **Web Debugging & Evaluation Console (`apps/web`, Vite + React 19 + TypeScript + `pnpm`)**:
   - **View 1 — Retrieval & Grounding Workbench**: Tenant/ACL inputs, 5 preset test queries (V2 Policy, Multi-Hop Graph, Conflict Pair, Unauthorized ACL, Unanswerable), retrieval stage toggles, grounded output, inline `[doc_id@version §section_path]` citations, conflict warning banner, abstention badge & reason, stacked stage latency breakdown bar (`bm25_ms`, `vector_ms`, `graph_ms`, `fusion_ms`, `rerank_ms`, `generation_ms`, `gateway_ms`), and candidate score table.
   - **View 2 — Incremental Sync & Reconcile Console**: Interactive sample ingest, repeat-ingest dedup check, double reconcile (`pass2`: `events_emitted: 0, writes_applied: 0`), temp doc ingest/delete, live `/v1/metrics` KPI cards, active backend badges, and operation JSON log.
   - **View 3 — Knowledge Compiler & Ontology Graph Explorer**: Live `/v1/corpus/overview` lifecycle breakdown (`active`/`deprecated`/`conflicted`), interactive clickable SVG ontology graph with typed relation legend and entity inspector, plus filterable compiled document and relation tables.
   - **View 4 — Golden Dataset Ablation Dashboard**: Reads real `/v1/eval/ablations` (`ablation_v2.json`), toggles `dev_regression` vs `blind_holdout`, displays full `B0..B4` table, 4 SVG comparison charts (`Recall@3`, `MRR@5`, `Hallucination Rate`, `P95 Latency`), and `english` vs `cjk_or_bilingual` breakdown.

---

## 2. Honest `B0..B4` Neural Cross-Encoder Ablation Findings (`reports/ablation_v2.md`)

Evaluated on the frozen `corpus_v1` (21 docs, 53 chunks, 52 entities, 26 edges) and frozen disjoint Golden Dataset v1 (`dev_regression` n=21; `blind_holdout` n=14) with `cross-encoder/ms-marco-MiniLM-L-6-v2` (CPU inference, warmed up before timing):

### `dev_regression` (Total=21, Answerable=15, Abstain/ACL=6)
| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0_vector_only` | 1.0000 | 0.9333 | 0.0000 | 0.4286 | 0.6667 | 0 | 1.413 | 1.782 |
| `B1_hybrid_bm25_vector` | 1.0000 | 0.9333 | 0.0000 | 0.4286 | 0.7333 | 0 | 1.126 | 1.371 |
| `B2_hybrid_bm25_vector_graph` | 1.0000 | 0.8667 | 0.0000 | 0.4286 | 0.6667 | 0 | 1.237 | 2.550 |
| `B3_full_veknow_deterministic` | 1.0000 | 0.9556 | 1.0000 | 0.0000 | 0.8667 | 0 | 2.296 | 3.764 |
| `B4_full_veknow_neural_cross_encoder` | 1.0000 | 0.9333 | 1.0000 | 0.0000 | 0.8000 | 0 | 109.469 | 152.087 |

### `blind_holdout` (Total=14, Answerable=10, Abstain/ACL=4)
| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0_vector_only` | 0.9000 | 0.8500 | 0.0000 | 0.4286 | 0.8000 | 0 | 0.914 | 1.024 |
| `B1_hybrid_bm25_vector` | 1.0000 | 1.0000 | 0.0000 | 0.4286 | 0.7000 | 0 | 1.033 | 1.152 |
| `B2_hybrid_bm25_vector_graph` | 1.0000 | 0.9500 | 0.0000 | 0.4286 | 0.6000 | 0 | 1.409 | 2.599 |
| `B3_full_veknow_deterministic` | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.8000 | 0 | 2.561 | 3.803 |
| `B4_full_veknow_neural_cross_encoder` | 0.9000 | 0.8500 | 1.0000 | 0.0000 | 0.7000 | 0 | 100.283 | 122.237 |

### Empirical Analysis (Strengths, Weaknesses, & Latency Delta)
- **English Performance**: On English queries (`dev_regression` n=19, `blind_holdout` n=12), `B4` achieves **`Recall@3 = 1.0000`**, **`MRR@5 = 1.0000`**, **`Abstention Acc = 1.0000`**, **`Hallucination Rate = 0.0000`**, and **`0` ACL leaks** on both splits — matching `B3` on ranking precision while using real neural semantic scoring.
- **CJK / Bilingual Weakness (Honest Finding)**: `cross-encoder/ms-marco-MiniLM-L-6-v2` is an English-only WordPiece model. On the 2 CJK/bilingual queries per split, CJK tokens fall out of vocabulary, dropping CJK MRR@5 from `0.6666 -> 0.5000` (`dev_regression`) and `1.0000 -> 0.2500` (`blind_holdout`, Recall@3 `1.0000 -> 0.5000`). This accounts for the entire aggregate drop between `B3` and `B4`.
- **Latency Delta**: On CPU (Apple Silicon arm64), neural reranking over ~16 candidates increases P50 from `2.30–2.56 ms` (`B3`) to `100.28–109.47 ms` (`B4`) and P95 from `3.76–3.80 ms` to `122.24–152.09 ms` (~40–45x delta, still well within interactive <200ms SLO).
- **Recommendation for Phase 3**: For multilingual/CJK enterprise deployments, swap `CROSS_ENCODER_MODEL` to a multilingual reranker such as `BAAI/bge-reranker-v2-m3` while keeping `ms-marco-MiniLM-L-6-v2` for lightweight English-only deployments.

---

## 3. Full Verification Matrix & Observed Outputs

| # | Suite | Status | Exact Command | Observed Output Summary |
| --- | --- | --- | --- | --- |
| 1 | Go `vet` & unit/race tests | **PASSED** | `cd services/gateway-sync && go vet ./... && go test -count=1 -v -race ./...` | `ok internal/gateway (1.611s)`, `ok internal/model (1.406s)`, `ok internal/sync (1.466s)` — 0 vet issues, 0 races (covers toggles, `/v1/eval/ablations`, `/v1/corpus/samples`, localhost CORS, Kafka dedup/DLQ) |
| 2 | Python `.venv` `pytest` (incl. real neural CE test) | **PASSED** | `cd services/knowledge-engine && HF_ENDPOINT=https://hf-mirror.com .venv/bin/pytest -v` | `24 passed, 1 skipped in 10.56s` (`test_real_neural_cross_encoder_inference PASSED`; live Docker test skipped unless `KNOWAI_LIVE_INFRA=1`) |
| 3 | Python zero-dep system `unittest` | **PASSED** | `cd services/knowledge-engine && PYTHONPATH=. ~/.local/native-python/bin/python3 -m unittest discover -s tests -v` | `Ran 25 tests in 2.732s — OK (skipped=2)` (confirms 100% zero-dependency Phase 1 compatibility) |
| 4 | Offline E2E regression | **PASSED** | `./scripts/test_e2e.sh` | `ALL CROSS-SERVICE CHECKS PASSED!` (`total_queries=7, abstained=3, p50=2.18ms, p95=2.72ms, sync_applied=23, dedup_skipped=10, dlq=0`) |
| 5 | Live Docker Kafka + Milvus + Neo4j E2E | **PASSED** | `./scripts/test_live_infra.sh` | `ALL LIVE KAFKA + MILVUS + NEO4J E2E CHECKS PASSED!` (Milvus `chunks=53`, Neo4j `entities=52, edges=26, chunks=53`, delete propagation 0 chunks/edges, `dlq=0`) |
| 6 | Neural `B0..B4` Ablation run | **PASSED** | `cd services/knowledge-engine && HF_ENDPOINT=https://hf-mirror.com PYTHONPATH=. .venv/bin/python -m know_ai.eval.run_ablation --include-neural` | Generated `reports/ablation_v2.json` and `reports/ablation_v2.md` (15s after model cached) |
| 7 | Web Console TypeScript & Vite build | **PASSED** | `cd apps/web && pnpm run typecheck && pnpm run build` | `tsc --noEmit` 0 errors; `vite build` succeeded in `362ms` (`dist/assets/index-*.js` 257.99 kB / gzip 78.27 kB) |
| 8 | Real Headless Chrome E2E & Screenshots | **PASSED** | `node scripts/test_web_e2e.mjs` | `ALL REAL-BROWSER E2E CHECKS PASSED WITH 0 CONSOLE/PAGE ERRORS!` across all 4 views + 6 verified PNG screenshots |

### Verified Browser Screenshots (`reports/screenshots/`)
- `reports/screenshots/01_workbench_v2_policy.png` (229,644 bytes) — View 1: V2 Policy grounded answer, inline citation, stacked stage latency bar, retrieved candidates table
- `reports/screenshots/01b_workbench_abstention.png` (187,507 bytes) — View 1: Unauthorized ACL abstention badge with 0 secret leak
- `reports/screenshots/02_sync_reconcile.png` (160,561 bytes) — View 2: Live metrics KPIs, ingest/dedup/double-reconcile logs (`pass2`: `events_emitted: 0, writes_applied: 0`)
- `reports/screenshots/03_compiler_ontology_graph.png` (285,157 bytes) — View 3: Lifecycle counts (`21 / 53`, `17 / 2 / 2`), interactive SVG ontology graph (25 nodes, 26 edges) with selected node inspector, document & relation tables
- `reports/screenshots/04_ablation_dev.png` (224,617 bytes) — View 4: `dev_regression` `B0..B4` metrics table, 4 SVG comparison charts, and language breakdown
- `reports/screenshots/04b_ablation_holdout.png` (217,802 bytes) — View 4: `blind_holdout` `B0..B4` metrics table, 4 SVG comparison charts, and language breakdown

---

## 4. Files Added / Modified in Phase 2B
- **Added**: `apps/web/` (`package.json`, `pnpm-workspace.yaml`, `pnpm-lock.yaml`, `tsconfig.json`, `vite.config.ts`, `index.html`, `src/main.tsx`, `src/App.tsx`, `src/api.ts`, `src/types.ts`, `src/styles.css`, `src/vite-env.d.ts`, `src/components/{RetrievalWorkbench,SyncConsole,CompilerGraphExplorer,AblationDashboard}.tsx`), `scripts/test_web_e2e.mjs`, `services/knowledge-engine/tests/test_reranker_and_api.py`, `reports/ablation_v2.{json,md}`, `reports/phase2b_report.md`, `reports/screenshots/*.png`.
- **Modified**: `services/knowledge-engine/know_ai/retrieval/{reranker.py,__init__.py}`, `know_ai/{models.py,engine.py,server.py}`, `know_ai/eval/run_ablation.py`, `services/gateway-sync/internal/{model/types.go,gateway/client.go,gateway/server.go,gateway/server_test.go}`, `.gitignore`, `README.md`, `docs/ARCHITECTURE.md`.

---

## 5. Rollback & Cleanup
- Default runtime remains zero-dependency offline mode (`RERANKER_BACKEND=deterministic`, `EVENT_BUS_BACKEND=memory`, `VECTOR_STORE_BACKEND=memory`, `GRAPH_STORE_BACKEND=memory`).
- All Phase 2A + 2B work resides uncommitted on `feat/phase2-production-stack`; `main` is untouched.
- To clean up Docker infra containers and volumes: `docker compose -f deploy/docker-compose.yml down -v`.
