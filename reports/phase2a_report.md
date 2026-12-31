# Know AI — Phase 2A Deliverable & Verification Report

- **Branch**: `feat/phase2-production-stack` (branched cleanly from `main`; no commits/pushes made)
- **Workspace**: `<repo-root>`
- **Status**: **ALL DELIVERABLES IMPLEMENTED & VERIFIED** (offline unit/race/E2E/ablation + live Docker Kafka, Milvus Standalone, and Neo4j Community E2E)

---

## 1. What You Can Now Run & Do

1. **Switch seamlessly between Phase 1 offline mode (default) and Phase 2A live production infrastructure**:
   - **Offline Default (`memory`)**: `EVENT_BUS_BACKEND=memory`, `VECTOR_STORE_BACKEND=memory`, `GRAPH_STORE_BACKEND=memory` — zero external dependencies, 100% backward compatible with all Phase 1 unit tests, `./scripts/test_e2e.sh`, and Golden Dataset `B0..B3` ablations.
   - **Live Production Stack (`kafka` + `milvus` + `neo4j`)**:
     - Go `gateway-sync` publishes `SyncEvent` payloads keyed by `doc_id` to `knowai.docs.sync`, consumes with consumer-group offset commits (`knowai-gateway-sync`), enforces producer+consumer idempotent deduplication (`0` duplicate writes), and routes unrecoverable failures to `knowai.docs.dlq`.
     - Python `knowledge-engine` persists and queries dense chunk embeddings in **Milvus Standalone** (`pymilvus` `MilvusClient`, `COSINE` `FLAT` index, `Strong` consistency, strict tenant/ACL/lifecycle filter expressions) and compiles/expands 1–2 hop ontology subgraphs in **Neo4j Community** (`neo4j` driver, unique `Entity`/`Chunk` constraints, idempotent `upsert_doc_graph` and `delete_doc`).
2. **Inspect Corpus, Lifecycle, Graph, and Backend Health for Phase 2B Web Console**:
   - Python engine exposes `GET /internal/overview` (and enriched `GET /healthz` with backend status metadata).
   - Go gateway proxies read-only `GET /v1/admin/overview` and `GET /v1/corpus/overview` (enforcing `X-Tenant-ID`), and exposes active backend status metadata in `GET /healthz` and `GET /v1/metrics`.
3. **Run One-Command Live Docker Infrastructure Verification**:
   - `./scripts/test_live_infra.sh` ensures Docker Desktop is running, starts `kafka`, `kafka-init`, `etcd`, `minio`, `milvus`, `neo4j`, waits for all healthchecks, and verifies full cross-service E2E directly against live Kafka, Milvus, and Neo4j.
4. **Build Phase 2B Immediately on Running Infra**:
   - All five Docker infrastructure containers (`know-ai-kafka`, `know-ai-etcd`, `know-ai-minio`, `know-ai-milvus`, `know-ai-neo4j`) are currently running and `healthy` on `127.0.0.1` (`9092`, `19530`/`9091`, `9000`/`9001`, `7474`/`7687`), pre-populated with the clean 21-doc / 53-chunk `acme-corp` corpus.

---

## 2. Files Created & Modified on `feat/phase2-production-stack`

### Created Files
- `deploy/.env.example` — Placeholder local dev env vars for Kafka, Milvus, MinIO, and Neo4j (no committed secrets)
- `services/gateway-sync/go.sum` — Go module checksums for `github.com/segmentio/kafka-go v0.4.47`
- `services/gateway-sync/internal/sync/kafka_bus.go` — Real `KafkaEventBus`, `KafkaConfig` validation/env loader, `NewEventBus`/`NewEventBusFromEnv` factory, lazy consumer-group reader, producer+consumer dedup, and DLQ routing
- `services/gateway-sync/internal/sync/kafka_bus_test.go` — Unit/race tests for factory, config validation, dedup/DLQ semantics, reconciler race safety, and opt-in `KNOWAI_LIVE_INFRA=1` live Kafka integration test
- `services/knowledge-engine/know_ai/retrieval/milvus_store.py` — Real `MilvusVectorStore` (`pymilvus` `MilvusClient`, schema/index bootstrap, `build_milvus_filter`, idempotent doc upsert/delete, `count_chunks`, health metadata)
- `services/knowledge-engine/know_ai/compiler/neo4j_store.py` — Real `Neo4jGraphStore` (`neo4j` driver, Community-compatible unique constraints & indexes, idempotent `upsert_doc_graph`/`delete_doc`, Cypher 1–2 hop expansion, `preview_graph`, health metadata)
- `services/knowledge-engine/tests/test_production_adapters.py` — Behavioral fake-driver unit tests for Milvus & Neo4j adapters, governance-to-Milvus lifecycle sync, backend factories, `/internal/overview`, plus opt-in `KNOWAI_LIVE_INFRA=1` live Milvus+Neo4j test
- `scripts/test_live_infra.sh` & `scripts/live_infra_e2e.py` — Live Docker infra startup, healthcheck waiter, and full cross-service Kafka + Milvus + Neo4j E2E verifier
- `reports/phase2a_report.md` — This report

### Modified Files
- `deploy/docker-compose.yml` — Replaced Qdrant with Milvus Standalone (`etcd`, `minio`, `milvus`), added dual-listener KRaft `kafka` + `kafka-init`, bounded-heap `neo4j` Community, arm64-compatible images with `mem_limit`, and `--profile app` for containerized services
- `.gitignore` — Preserved `.env` and `.venv/` ignoring while allowing `deploy/.env.example`
- `services/gateway-sync/go.mod`, `Dockerfile`, `cmd/gateway/main.go` — Wired `kafka-go`, env-selected EventBus factory, topic ensure, and clean shutdown
- `services/gateway-sync/internal/sync/bus.go`, `internal/model/types.go`, `internal/gateway/metrics.go`, `internal/gateway/client.go`, `internal/gateway/server.go`, `internal/gateway/server_test.go` — Added `BackendReporter`, backend metadata in `/healthz` and `/v1/metrics`, and `/v1/admin/overview` + `/v1/corpus/overview` proxy endpoints
- `services/knowledge-engine/pyproject.toml`, `Dockerfile` — Updated optional dependency groups (`infra`, `rerank`, `dev`), fixed editable build config, and created isolated `.venv` via `uv`
- `services/knowledge-engine/know_ai/retrieval/vector.py`, `pipeline.py`, `__init__.py` — Cleaned up Qdrant stub in favor of `MilvusVectorStore`, added tenant/ACL/lifecycle filter propagation to `VectorStore.search`
- `services/knowledge-engine/know_ai/compiler/ontology.py`, `governance.py`, `__init__.py` — Generalized `GraphStore` contract (`upsert_doc_graph`, `delete_doc`, `delete_governance_edges`, `preview_graph`, `backend_info`) and exported `Neo4jGraphStore`
- `services/knowledge-engine/know_ai/engine.py`, `server.py` — Added env-driven `KnowledgeEngine.from_env()`, sibling-doc governance re-sync to VectorStore, `/internal/overview`, and backend health reporting
- `docs/ARCHITECTURE.md`, `README.md` — Updated architecture diagrams, env var reference, storage guarantees, and Phase 2A commands

---

## 3. Verification Matrix & Observed Outputs

| # | Suite | Status | Exact Command | Summary of Observed Result |
| --- | --- | --- | --- | --- |
| 1 | Go `vet` & unit/race tests | **PASSED** | `cd services/gateway-sync && go vet ./... && go test -count=1 -v -race ./...` | `ok internal/gateway (1.672s)`, `ok internal/model (1.218s)`, `ok internal/sync (1.534s)` — 0 vet issues, 0 race warnings (`TestKafkaEventBusLiveIntegration` skipped without `KNOWAI_LIVE_INFRA=1`) |
| 2 | Go live Kafka test (race) | **PASSED** | `cd services/gateway-sync && KNOWAI_LIVE_INFRA=1 go test -count=1 -v -race -run TestKafkaEventBusLiveIntegration ./internal/sync` | `PASS TestKafkaEventBusLiveIntegration (0.28s)` against live `127.0.0.1:9092` (`ok 1.456s`) |
| 3 | Python unit tests (`.venv` `pytest` & `unittest`) | **PASSED** | `cd services/knowledge-engine && .venv/bin/pytest -v && .venv/bin/python -m unittest discover -s tests -v` | `pytest`: `19 passed, 1 skipped in 2.60s`; `unittest`: `Ran 20 tests in 2.333s — OK (skipped=1)` (live test gated by `KNOWAI_LIVE_INFRA=1`); also passed under system zero-dep `python3` |
| 4 | Python live Milvus + Neo4j test | **PASSED** | `cd services/knowledge-engine && KNOWAI_LIVE_INFRA=1 NEO4J_PASSWORD=change_me_local_dev .venv/bin/pytest -v -k LiveInfraAdapterTests` | `test_live_milvus_and_neo4j_roundtrip PASSED` (`1 passed, 19 deselected in 3.86s`) |
| 5 | Phase 1 Offline E2E regression | **PASSED** | `./scripts/test_e2e.sh` | `ALL CROSS-SERVICE CHECKS PASSED!` (`total_queries=7, abstained=3, p50=2.23ms, p95=2.691ms, sync_applied=23, dedup_skipped=10, dlq=0`) |
| 6 | Golden Dataset `B0..B3` Ablation regression | **PASSED** | `cd services/knowledge-engine && PYTHONPATH=. .venv/bin/python -m know_ai.eval.run_ablation` | Zero regressions vs Phase 1: `dev_regression` B3 `Recall@3=1.0000, MRR@5=0.9556, Abstention=1.0000, Hallucination=0.0000, ACL Leaks=0`; `blind_holdout` B3 `Recall@3=1.0000, MRR@5=1.0000, Abstention=1.0000, Hallucination=0.0000, ACL Leaks=0` |
| 7 | Live Docker Kafka + Milvus + Neo4j E2E | **PASSED** | `./scripts/test_live_infra.sh` | `ALL LIVE KAFKA + MILVUS + NEO4J E2E CHECKS PASSED!` (details below) |

### Key Excerpts from Live Docker E2E (`./scripts/test_live_infra.sh`)
```text
[LIVE-E2E] Container know-ai-kafka is healthy (0s).
[LIVE-E2E] Container know-ai-etcd is healthy (0s).
[LIVE-E2E] Container know-ai-minio is healthy (0s).
[LIVE-E2E] Container know-ai-milvus is healthy (0s).
[LIVE-E2E] Container know-ai-neo4j is healthy (0s).
[LIVE-E2E] /healthz confirmed active kafka + milvus + neo4j backends.
[LIVE-E2E] Incremental ingest via Kafka passed: published=10 applied=10
[LIVE-E2E] Repeat ingest dedup verified: dedup_skipped=10 applied=0
[LIVE-E2E] Reconcile pass 1 via Kafka: missing=11 writes=11
[LIVE-E2E] Double reconcile 0-duplicate verified directly in Milvus (chunks=53) and Neo4j (entities=52, edges=26, chunks=53).
[LIVE-E2E] Authorized V2 hybrid query passed (citations=['pol-data-retention-v2'], vector_ms=357.892, graph_ms=33.859, gateway_ms=407.172)
[LIVE-E2E] Multi-hop Neo4j graph query passed (citations=['arch-order-gateway', 'arch-order-gateway', 'runbook-hsm-failover'], graph_ms=32.615)
[LIVE-E2E] Conflict warning query passed (warnings=1)
[LIVE-E2E] Unauthorized ACL query blocked cleanly (abstained=True, reason=low_rerank_confidence)
[LIVE-E2E] Cross-tenant boundary rejected with HTTP 403
[LIVE-E2E] Unanswerable query abstained cleanly (reason=unsupported_identifier)
[LIVE-E2E] Delete propagation verified directly in BOTH Milvus (0 chunks) and Neo4j (0 chunks, 0 edges).
[LIVE-E2E] /v1/metrics confirmed: backend=kafka dlq=0 queries=8 p50=404.529ms p95=425.411ms sync_applied=23 dedup_skipped=10
[LIVE-E2E] ALL LIVE KAFKA + MILVUS + NEO4J E2E CHECKS PASSED!
```

### Live Container Status (Left Running & Healthy for Phase 2B)
```text
NAMES            STATUS                  PORTS
know-ai-milvus   Up 7 hours (healthy)    127.0.0.1:9091->9091/tcp, 127.0.0.1:19530->19530/tcp
know-ai-minio    Up 16 hours (healthy)   127.0.0.1:9000-9001->9000-9001/tcp
know-ai-etcd     Up 16 hours (healthy)   2379-2380/tcp
know-ai-kafka    Up 16 hours (healthy)   127.0.0.1:9092->9092/tcp
know-ai-neo4j    Up 16 hours (healthy)   127.0.0.1:7474->7474/tcp, 7473/tcp, 127.0.0.1:7687->7687/tcp
```

---

## 4. Known Limitations, Risks & Rollback Steps

### Known Limitations & Risks
- **Cold-start BM25/metadata hydration**: `KnowledgeEngine` persists vector chunks in Milvus and entity/relation/chunk graphs in Neo4j, while BM25 inverted index and `VersionGovernanceEngine` state are currently rebuilt in memory per process lifecycle (full cold-restart hydration from Milvus/Neo4j is deferred to Phase 2B/3).
- **MinIO upstream Docker Hub deprecation**: Docker Hub removed official `minio/minio` pulls, so `deploy/docker-compose.yml` uses the multi-arch arm64/amd64 `cgr.dev/chainguard/minio:latest` image with a zero-dependency bash `/dev/tcp` healthcheck.
- **Registry mirror note for China networks**: `milvusdb/milvus:v2.5.4` (616 MB) can throttle from Docker Hub directly; pulling via `docker.m.daocloud.io/milvusdb/milvus:v2.5.4` and tagging locally as `milvusdb/milvus:v2.5.4` works cleanly.
- **Single-node local dev topology**: Kafka KRaft, Milvus Standalone, and Neo4j Community run single-node with bounded memory (`~5.5 GB` total limit) and placeholder dev credentials (`deploy/.env.example`), suitable for local macOS arm64 development, not HA production.

### Rollback & Cleanup Steps
1. **Instant runtime fallback to Phase 1 offline mode**: Run services with default env vars (`EVENT_BUS_BACKEND=memory`, `VECTOR_STORE_BACKEND=memory`, `GRAPH_STORE_BACKEND=memory`).
2. **Stop and clean Docker containers & volumes**:
   ```bash
   docker compose -f deploy/docker-compose.yml down -v
   ```
3. **Git branch rollback**: All changes live uncommitted on `feat/phase2-production-stack`; `main` is completely untouched (`git checkout main` restores Phase 1 immediately).
