# Know AI — Wave 1 Turnkey Containerized Demo Deployment Report

**Branch**: `feat/phase2-production-stack`  
**Scope**: Wave 1 Turnkey Containerized Demo Deployment (P0-2, P0-4, P1-1, P1-2, P1-3, P1-4, P2-1, P2-2)  
**Verification Date**: 2026-12-30

---

## 1. What the Owner Can Now Run & Do

With Wave 1 complete, Know AI runs as a **single-command turnkey containerized stack** backed by live Apache Kafka (KRaft), Milvus Standalone (`etcd` + `minio` + `milvus`), Neo4j Community, Python Knowledge Engine, Go Gateway & Sync Engine, and Nginx-served React Web Console:

```bash
# Launch the full containerized stack (builds images on first run)
docker compose -f deploy/docker-compose.yml --profile app up -d --build

# Check container health (8 running healthy + kafka-init Exited 0)
docker compose -f deploy/docker-compose.yml --profile app ps -a

# Open the Web Debugging & Evaluation Console
open http://127.0.0.1:4173
```

Inside `http://127.0.0.1:4173`:
1. **Sync & Reconcile Console**: One-click **Ingest 10 Sample Docs** or **Run Double Reconcile** automatically registers the 18 bilingual ontology terms via `POST /v1/ontology` before ingesting/reconciling the 21 enterprise documents into live Kafka + Milvus + Neo4j, displaying `ontology_terms_registered` in the operation log.
2. **Retrieval & Grounding Workbench**: Execute live hybrid BM25 + Milvus Vector + Neo4j 1–2 hop Graph queries, including Chinese alias multi-hop queries (`订单网关通过令牌库间接依赖的硬件安全模块仲裁要求是什么？`), V2 versioned policy filtering, conflict warning banners, unauthorized ACL abstention, cross-tenant 403 isolation, and unanswerable abstention.
3. **Compiler & Ontology Graph Explorer**: Inspect live Neo4j entity nodes (25) and typed relation edges (26) rendered interactively.
4. **Golden Dataset Ablation Dashboard**: Inspect real `ablation_v2.json` (`B0..B4`) across `dev_regression` and `blind_holdout`, served directly from the mounted `/app/reports` volume without container path errors.
5. **Phase 1 Offline Mode Preserved**: Local `memory` + `deterministic` development, unit tests, and `./scripts/test_e2e.sh` remain 100% intact and green.

---

## 2. Files Created & Modified

### Created Files
- `apps/web/Dockerfile` — Multi-stage Node 22 Alpine (`pnpm` build with configurable `NPM_REGISTRY`) → `nginx:1.27-alpine` static SPA + reverse proxy (`76.3 MB`).
- `apps/web/.dockerignore` — Excludes `node_modules/`, `dist/`, `.DS_Store`, `*.log` (`110.44 kB` build context).
- `apps/web/nginx.conf` — SPA fallback (`try_files $uri $uri/ /index.html`), reverse-proxies `/v1/` and `/healthz` to `http://gateway-sync:8080` preserving `Host`, `X-Tenant-ID`, `X-Real-IP`, `X-Forwarded-For`, and `client_max_body_size 16m`.
- `services/knowledge-engine/.dockerignore` — Excludes `.venv/`, `venv/`, `__pycache__/`, `*.py[cod]`, `.pytest_cache/`, `*.egg-info/`, `.DS_Store` (`187.78 kB` build context).
- `services/gateway-sync/.dockerignore` — Excludes `bin/`, `gateway`, `gateway-sync`, `*.test`, `.DS_Store` (`114.33 kB` build context).
- `services/knowledge-engine/tests/test_wave1_hardening.py` — Unit regression tests for shallow container `default_repo_root()`, `KNOW_AI_CORPUS_DIR` / `KNOW_AI_REPORTS_DIR` overrides, Milvus & Neo4j transient startup retry/backoff recovery, and `KNOW_AI_ABSTENTION_THRESHOLD` parsing, wiring, and validation.
- `reports/wave1_deploy_report.md` — This verification and deployment report.

### Modified Files
- `services/knowledge-engine/know_ai/eval/corpus_loader.py` — Fixed `default_repo_root()` (P0-2) to walk `parents` safely for `data`/`reports` before falling back to `parents[4]` (only when `len(parents) > 4`), `Path.cwd()`, or `/app`; `load_corpus_manifest()` also honors `KNOW_AI_CORPUS_DIR`.
- `services/knowledge-engine/know_ai/server.py` — Hardened whitespace stripping on `KNOW_AI_CORPUS_DIR` and `KNOW_AI_REPORTS_DIR`.
- `services/knowledge-engine/know_ai/retrieval/pipeline.py` — Added `config` attribute to `HybridRetrievalPipeline` and `base` inheritance to `PipelineConfig.from_dict()` so `abstention_threshold` persists across per-query retrieval toggles.
- `services/knowledge-engine/know_ai/engine.py` — Wired `KNOW_AI_ABSTENTION_THRESHOLD` (`parse_abstention_threshold_from_env()`, `[0.0, 1.0]`, default `0.36`, clear `ValueError` on invalid input) into `KnowledgeEngine.from_env()` and `engine.pipeline.config.abstention_threshold` (P1-3).
- `services/knowledge-engine/know_ai/retrieval/milvus_store.py` & `services/knowledge-engine/know_ai/compiler/neo4j_store.py` — Added bounded connection/bootstrap retry with backoff (`KNOW_AI_BACKEND_CONNECT_RETRIES=12`, `KNOW_AI_BACKEND_CONNECT_BACKOFF_SEC=2.0`) to absorb Milvus gRPC and Neo4j Bolt 7687 warm-up races (P1-2).
- `services/knowledge-engine/Dockerfile` — Added `ARG EXTRAS=infra` (optional `infra,rerank`) and `ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple` (P2-1 / P2-2).
- `services/gateway-sync/internal/model/types.go`, `internal/gateway/client.go`, `internal/gateway/server.go`, `cmd/gateway/main.go`, `internal/gateway/server_test.go` — Added `POST /v1/ontology` proxy endpoint with strict `X-Tenant-ID` enforcement and JSON validation (P1-4), configurable `CORS_ALLOWED_ORIGINS` allowlist (P1-3), lightweight `-healthcheck` CLI probe flag for container healthchecks, and Go unit tests covering both features.
- `services/gateway-sync/Dockerfile` — Updated to `golang:1.27-alpine` + `alpine:3.21` with `ARG GOPROXY=https://goproxy.cn,direct` (`32.1 MB` final image).
- `apps/web/src/api.ts` & `apps/web/src/components/SyncConsole.tsx` — Added `api.registerOntology(...)` and wired automatic ontology registration into SyncConsole sample ingest and double reconcile flows with `ontology_terms_registered` logged (P1-4).
- `deploy/docker-compose.yml` & `deploy/.env.example` — Added `web` service (`profiles: ["app"]`, `mem_limit: 128m`), read-only `../data:/app/data:ro` and `../reports:/app/reports:ro` mounts, `KNOW_AI_CORPUS_DIR` / `KNOW_AI_REPORTS_DIR` / `KNOW_AI_REFERENCE_TIME` / `KNOW_AI_BACKEND_CONNECT_*` / `RERANKER_BACKEND` / `CROSS_ENCODER_MODEL` / `HF_ENDPOINT` / `CORS_ALLOWED_ORIGINS`, consistent `${BIND_HOST:-127.0.0.1}` port bindings, `healthcheck` + `restart: unless-stopped` on all app services, and `gateway-sync` `depends_on` waiting on `knowledge-engine` healthy + `kafka` healthy + `kafka-init` completed successfully.
- `README.md` — Documented turnkey Docker Compose startup, optional overrides, and teardown commands.

---

## 3. Exact Verification Commands & Observed Results

| Check | Exact Command | Result | Observed Details |
| --- | --- | --- | --- |
| **Go vet + race unit tests** | `cd services/gateway-sync && go vet ./... && go test -count=1 -v -race ./...` | **PASSED** | All packages passed (`internal/gateway`, `internal/model`, `internal/sync`), including `TestGatewayOntologyEndpointAndCORSAllowedOrigins`; 1 live-Kafka test skipped without `KNOWAI_LIVE_INFRA=1`. |
| **Python pytest suite** | `cd services/knowledge-engine && HF_ENDPOINT=https://hf-mirror.com .venv/bin/pytest -v` | **PASSED** | `28 passed, 1 skipped in 10.05s` (all 4 new Wave 1 tests in `test_wave1_hardening.py` + real neural Cross-Encoder inference passed; 1 live-infra test skipped without `KNOWAI_LIVE_INFRA=1`). |
| **Web typecheck & build** | `cd apps/web && pnpm run typecheck && pnpm run build` | **PASSED** | 0 TypeScript errors; Vite production bundle built (`dist/index.html`, `dist/assets/index-*.{css,js}`). |
| **Phase 1 offline E2E** | `./scripts/test_e2e.sh` | **PASSED** | All cross-service memory/deterministic checks passed (ingest dedup, double reconcile idempotency, V2 policy, conflict warning, ACL abstention, cross-tenant 403, unanswerable abstention, delete propagation, metrics). |
| **Compose config validation** | `docker compose -f deploy/docker-compose.yml --profile app config` | **PASSED** | Validated all 9 services (`etcd`, `minio`, `milvus`, `neo4j`, `knowledge-engine`, `kafka`, `kafka-init`, `gateway-sync`, `web`). |
| **Docker image builds** | `docker compose -f deploy/docker-compose.yml --profile app build --progress=plain` | **PASSED** | All 3 images built cleanly with small contexts: `knowledge-engine` (`187.78 kB` context, `507 MB` image), `gateway-sync` (`114.33 kB` context, `32.1 MB` image), `web` (`110.44 kB` context, `76.3 MB` image). |
| **Live stack startup** | `docker compose -f deploy/docker-compose.yml --profile app up -d` | **PASSED** | All 8 running services reached `healthy` + `kafka-init` `Exited (0)` in ~32s. |
| **Real headless Chrome UI E2E** | `node .../verify_container_ui.mjs` against `http://127.0.0.1:4173` | **PASSED** | Header badges verified live `kafka + milvus + neo4j`; all 4 views passed (Sync ingest 10 + auto ontology registration, repeat dedup, double reconcile; Workbench V2 policy, conflict banner, ACL abstention, unanswerable abstention; Compiler graph `nodes=25, edges=26`; Ablation Dashboard `B0..B4` on `dev_regression` + `blind_holdout`) with **0 console/page errors**. |
| **Live containerized API E2E** | `python3 .../verify_container_api.py` against `http://127.0.0.1:4173` | **PASSED** | Verified `GET /` (200 SPA), `GET /healthz` (`kafka+milvus+neo4j`), `GET /v1/corpus/samples` (21 docs + 18 ontology terms), `GET /v1/eval/ablations` (`ablation_v2.json`), `POST /v1/ontology` (`count=18`), `POST /v1/ingest` ×2 dedup, `POST /v1/sync/reconcile` ×2 (`events=0, writes=0, unchanged=21`), V2 policy (`pol-data-retention-v2`), Chinese alias multi-hop (`订单网关通过令牌库间接依赖的硬件安全模块仲裁要求是什么？` → `abstained=False`, citations `['arch-order-gateway', 'arch-token-vault', 'arch-ledger-sync']`, 2-hop graph path `OrderGateway -DEPENDS_ON-> TokenVault -REQUIRES-> HSMCluster`), bilingual HSM multi-hop (`citations=['arch-order-gateway', 'arch-token-vault', 'arch-hsm-cluster']`), conflict warning (`warnings=1`), unauthorized ACL abstention (`abstained=True`, 0 leaks), cross-tenant HTTP `403`, unanswerable (`unsupported_identifier`). |

### Observed `docker compose -f deploy/docker-compose.yml --profile app ps -a` Output

```text
NAME                       IMAGE                             COMMAND                  SERVICE            CREATED         STATUS                     PORTS
know-ai-etcd               quay.io/coreos/etcd:v3.5.18       "etcd -advertise-cli…"   etcd               2 minutes ago   Up 2 minutes (healthy)     2379-2380/tcp
know-ai-gateway-sync       deploy-gateway-sync               "/app/gateway"           gateway-sync       2 minutes ago   Up 2 minutes (healthy)     127.0.0.1:8080->8080/tcp
know-ai-kafka              apache/kafka:3.8.0                "/__cacert_entrypoin…"   kafka              2 minutes ago   Up 2 minutes (healthy)     127.0.0.1:9092->9092/tcp
know-ai-kafka-init         apache/kafka:3.8.0                "/bin/sh -c '/opt/ka…"   kafka-init         2 minutes ago   Exited (0) 2 minutes ago
know-ai-knowledge-engine   deploy-knowledge-engine           "python3 -m know_ai.…"   knowledge-engine   2 minutes ago   Up 2 minutes (healthy)     127.0.0.1:8001->8001/tcp
know-ai-milvus             milvusdb/milvus:v2.5.4            "/tini -- milvus run…"   milvus             2 minutes ago   Up 2 minutes (healthy)     127.0.0.1:9091->9091/tcp, 127.0.0.1:19530->19530/tcp
know-ai-minio              cgr.dev/chainguard/minio:latest   "/usr/bin/minio serv…"   minio              2 minutes ago   Up 2 minutes (healthy)     127.0.0.1:9000-9001->9000-9001/tcp
know-ai-neo4j              neo4j:5.24-community              "tini -g -- /startup…"   neo4j              2 minutes ago   Up 2 minutes (healthy)     127.0.0.1:7474->7474/tcp, 7473/tcp, 7687->7687/tcp
know-ai-web                deploy-web                        "/docker-entrypoint.…"   web                2 minutes ago   Up 2 minutes (healthy)     127.0.0.1:4173->80/tcp
```

---

## 4. Remaining Wave 2 Items

Wave 1 deliberately focuses on turnkey containerized deployment and reliability hardening. The following production-readiness items remain scoped for Wave 2:

1. **Cold-Restart Hydration & Persistent State Recovery**: `KnowledgeEngine._docs`, `_chunks`, BM25 index, and `gateway-sync` `IndexState` are still held in process memory; restarting `knowledge-engine` or `gateway-sync` requires hydrating from persistent metadata / Milvus + Neo4j or running `/v1/sync/reconcile`.
2. **Authentication & Strict ACL Hardening**: Replace caller-asserted `X-Tenant-ID` / `acl_scopes` with signed JWT/OIDC verification at the gateway, remove `"*"` wildcard ACL bypass in retrieval filters, and enforce TLS/auth on internal service links.
3. **Production Neural Embeddings & Grounded LLM Synthesis**: Upgrade from `DeterministicDenseEmbedder` and extractive `GroundedAnswerBuilder` to real dense/multilingual embedding models and an LLM synthesis backend with citation-verification guardrails.

---

## 5. Rollback Method

- **Stop containerized stack without data loss**:
  ```bash
  docker compose -f deploy/docker-compose.yml --profile app down
  ```
- **Full environment cleanup (containers + volumes + locally built app images)**:
  ```bash
  docker compose -f deploy/docker-compose.yml --profile app down -v --rmi local
  ```
- **Revert to host-run / Phase 1 offline mode**:
  No Phase 1 offline defaults were changed (`EVENT_BUS_BACKEND=memory`, `VECTOR_STORE_BACKEND=memory`, `GRAPH_STORE_BACKEND=memory`, `RERANKER_BACKEND=deterministic`). Host scripts (`./scripts/test_e2e.sh`, `go test`, `.venv/bin/pytest`, `pnpm run dev`) continue working without Docker. To discard Wave 1 uncommitted working-tree changes in git if needed, inspect with `git status` and restore specific files via `git checkout -- <file>`.
