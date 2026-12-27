# Know AI — Phase 1 Deliverable Report

## 1. What the Owner Can Now Run & Do
- **Run Go Gateway & Incremental Sync Engine tests with race detection** (`go vet ./...`, `go test -v -race ./...`) locally with zero external dependencies (Go `1.27.5 darwin/arm64` installed into `~/.local/go` with symlink `~/.local/bin/go`).
- **Run Python Knowledge Engine tests** (`python3 -m unittest discover -s tests -v` or `/opt/anaconda3/bin/pytest -v`) covering structure-preserving Markdown/table chunking, ontology graph 1-2 hop traversal, version deprecation & active policy conflict detection, BM25/Dense/Graph retrieval + RRF + Cross-Encoder reranking, ACL isolation, and the Abstention Gate.
- **Run the live Cross-Service Go <-> Python E2E integration test** (`./scripts/test_e2e.sh`) starting both services on ephemeral localhost ports and validating incremental ingestion, idempotent deduplication, dual-pass zero-duplicate reconciliation, delete propagation, multi-tenant 403 boundaries, ACL blocking, grounded citations, conflict warnings, abstention, and `/v1/metrics`.
- **Run the controlled Golden Dataset v1 ablation benchmark (`B0`..`B3`)** (`PYTHONPATH=. python3 -m know_ai.eval.run_ablation`) to reproduce measured Recall@3, MRR@5, Abstention Accuracy, Hallucination Rate, Citation Support Rate, ACL Leaks, and P50/P95 Latency on strictly disjoint `dev_regression` and `blind_holdout` splits (`reports/ablation_v1.json`, `reports/ablation_v1.md`).
- **Start both services manually** on localhost or review `deploy/docker-compose.yml` for Phase 2 Kafka + Qdrant + Neo4j deployment.

## 2. Directory & File Summary (`/Users/zhenjietang/Documents/SynologyDrive/workspace/active/know-ai`)
- **Documentation & Infra**:
  - `README.md` — Project overview, 4-layer architecture summary, and quick-start commands.
  - `docs/ARCHITECTURE.md` — veKnow 4-layer mapping to Go + Python, API/event contracts, ACL/lifecycle governance model, latency telemetry, Golden Dataset methodology, limitations, risks, and rollback plan.
  - `deploy/docker-compose.yml` — Phase 2 local infrastructure blueprint (Kafka, Qdrant, Neo4j, Go Gateway, Python Knowledge Engine; zero committed secrets).
- **Go Service (`services/gateway-sync`)**:
  - `go.mod`, `Dockerfile`, `cmd/gateway/main.go`
  - `internal/model/types.go`, `internal/model/types_test.go` — `DocumentEnvelope`, `SyncEvent`, `QueryRequest`/`QueryResponse`, `LatencyBreakdown`, `ReconcileReport`, `MetricsSnapshot`.
  - `internal/sync/bus.go`, `internal/sync/reconciler.go`, `internal/sync/reconciler_test.go` — `EventBus` interface, `MemoryEventBus` (idempotent dedup, offsets, retries, DLQ), `KafkaEventBusStub`, `IndexState`, and drift-repair `Reconciler`.
  - `internal/gateway/client.go`, `internal/gateway/metrics.go`, `internal/gateway/server.go`, `internal/gateway/server_test.go` — HTTP gateway (`/healthz`, `/v1/ingest`, `/v1/sync/reconcile`, `/v1/query`, `/v1/metrics`), `HTTPEngineClient` with timeouts, ACL/tenant validation, rolling P50/P95 tracker.
- **Python Service (`services/knowledge-engine`)**:
  - `pyproject.toml`, `Dockerfile`, `know_ai/models.py`, `know_ai/text.py`, `know_ai/engine.py`, `know_ai/server.py` (stdlib `ThreadingHTTPServer` + optional `create_fastapi_app` adapter).
  - `know_ai/compiler/`: `parser.py` (heading-scoped prose & header-intact table chunker), `ontology.py` (`GraphStore`, `InMemoryGraphStore`, `Neo4jGraphStoreAdapter`, `OntologyGraphBuilder`), `governance.py` (`VersionGovernanceEngine` for `active`/`deprecated`/`expired`/`conflicted`).
  - `know_ai/retrieval/`: `bm25.py`, `vector.py` (`Embedder`, `DeterministicDenseEmbedder`, `VectorStore`, `InMemoryVectorStore`, `QdrantVectorStoreAdapter`), `graph.py`, `reranker.py` (`CrossEncoderReranker`, `DeterministicCrossEncoder`, `SentenceTransformersCrossEncoder`), `pipeline.py` (`HybridRetrievalPipeline`, `PipelineConfig`).
  - `know_ai/generation/grounded.py` — Grounded snippet builder, inline citations `[doc_id@version §section_path]`, conflict warnings, calibrated Abstention Gate.
  - `know_ai/eval/`: `corpus_loader.py`, `metrics.py`, `run_ablation.py`.
  - `tests/`: `test_compiler.py`, `test_retrieval_and_generation.py`, `test_server_and_eval.py`.
- **Data, Reports & E2E Scripts**:
  - `data/corpus_v1/`: `manifest.json`, `ontology.json`, and 21 enterprise Markdown docs under `docs/`.
  - `data/golden_dataset_v1/`: `dev_regression.json` (21 queries) and `blind_holdout.json` (14 queries), verified strictly disjoint.
  - `reports/`: `ablation_v1.json`, `ablation_v1.md`, `phase1_deliverable_report.md`.
  - `scripts/`: `test_e2e.sh`, `e2e_runner.py`.

## 3. Exact Run Commands, Test Commands & Observed Results

| Check | Exact Command | Status | Observed Output Summary |
| --- | --- | --- | --- |
| Go Toolchain Setup | Official Go 1.27.5 arm64 archive from `golang.google.cn` verified by SHA-256 into `~/.local/go` (`~/.local/bin/go`) | **PASSED** | `go version go1.27.5 darwin/arm64` (Note: `brew install go` failed/hung because local Homebrew is at deprecated Intel `/usr/local` prefix on arm64 macOS 27 and attempted to curl `raw.githubusercontent.com`, which timed out; official Google Go China mirror archive succeeded with verified SHA-256.) |
| Go Vet | `cd services/gateway-sync && go vet ./...` | **PASSED** | Exit code 0, zero warnings. |
| Go Unit & Race Tests | `cd services/gateway-sync && go test -v -race ./...` | **PASSED** | 8/8 tests PASS across `internal/gateway` (1.727s), `internal/model` (1.526s), `internal/sync` (1.533s); zero race conditions. |
| Python Unit Tests (`unittest`) | `cd services/knowledge-engine && PYTHONPATH=. python3 -m unittest discover -s tests -v` | **PASSED** | 15/15 tests OK in 1.644s. |
| Python Unit Tests (`pytest`) | `cd services/knowledge-engine && /opt/anaconda3/bin/pytest -v` | **PASSED** | 15 passed in 1.77s. |
| Cross-Service Go <-> Python E2E | `./scripts/test_e2e.sh` | **PASSED** | Built Go binary, launched Python engine + Go gateway on ephemeral ports, verified 10-doc incremental ingest, 10-doc repeat dedup (`applied=0`), reconcile pass 1 (`missing=11, unchanged=10, writes=11`), reconcile pass 2 (`events=0, writes=0, unchanged=21`), versioned V2 citation (`gateway_ms=2.743`), conflict warning (`warnings=1`), unauthorized ACL abstention (0 leaks), cross-tenant HTTP 403, unanswerable abstention (`unsupported_identifier`), delete propagation, and `/v1/metrics` (`total_queries=7, abstained=3, p50=2.297ms, p95=2.743ms, dlq=0`). |
| Golden Dataset Ablation (`B0`..`B3`) | `cd services/knowledge-engine && PYTHONPATH=. python3 -m know_ai.eval.run_ablation` | **PASSED** | Wrote `reports/ablation_v1.json` and `reports/ablation_v1.md` across 21 corpus docs (53 chunks, 52 entities, 26 edges; lifecycle: 17 active, 2 deprecated, 2 conflicted). |
| Docker Compose Phase 2 Stack | `docker compose -f deploy/docker-compose.yml up` | **NOT RUN** | Blueprint provided for Phase 2; intentionally not started in offline Phase 1. |

## 4. Actual Measured Ablation Results (`v1.0.0`)

### Split: `dev_regression` (Total=21, Answerable=15, Abstain/ACL=6)
| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0_vector_only` | 1.0000 | 0.9333 | 0.0000 | 0.4286 | 0.6667 | 0 | 0.940 | 1.048 |
| `B1_hybrid_bm25_vector` | 1.0000 | 0.9333 | 0.0000 | 0.4286 | 0.7333 | 0 | 1.043 | 1.190 |
| `B2_hybrid_bm25_vector_graph` | 1.0000 | 0.8667 | 0.0000 | 0.4286 | 0.6667 | 0 | 1.313 | 2.703 |
| `B3_full_veknow_pipeline` | 1.0000 | 0.9556 | 1.0000 | 0.0000 | 0.8667 | 0 | 2.379 | 4.012 |

### Split: `blind_holdout` (Total=14, Answerable=10, Abstain/ACL=4)
| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0_vector_only` | 0.9000 | 0.8500 | 0.0000 | 0.4286 | 0.8000 | 0 | 0.893 | 1.012 |
| `B1_hybrid_bm25_vector` | 1.0000 | 1.0000 | 0.0000 | 0.4286 | 0.7000 | 0 | 1.021 | 1.131 |
| `B2_hybrid_bm25_vector_graph` | 1.0000 | 0.9500 | 0.0000 | 0.4286 | 0.6000 | 0 | 1.394 | 2.562 |
| `B3_full_veknow_pipeline` | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.8000 | 0 | 2.535 | 3.768 |

## 5. Known Limitations, Risks & Rollback Method
- **Offline Phase 1 Backends**: Embeddings (`DeterministicDenseEmbedder`), reranker (`DeterministicCrossEncoder`), vector store (`InMemoryVectorStore`), graph store (`InMemoryGraphStore`), and event bus (`MemoryEventBus`) are deterministic in-memory implementations for 100% offline reproducibility. Phase 2 swaps in Kafka, Qdrant, Neo4j, and neural embeddings/cross-encoder via the defined interfaces and `deploy/docker-compose.yml`.
- **Extractive Grounding vs LLM Synthesis**: Answers are citation-backed extractive snippets rather than generative LLM prose; Citation Support Rate (`0.8667` dev / `0.8000` holdout) reflects cases where multi-hop or cross-lingual snippets cite the right document but do not synthesize every English keyword verbatim across two chunks.
- **Unranked Graph Expansion Tradeoff**: As measured in `B2`, adding 1-2 hop graph candidates into raw RRF without reranking slightly lowers raw MRR@5 (`0.9333 -> 0.8667` dev, `1.0000 -> 0.9500` holdout); pairing Graph retrieval with Cross-Encoder reranking + Version Governance (`B3`) restores top-rank precision (`0.9556` dev, `1.0000` holdout) and eliminates hallucinations (`0.0000`).
- **Go Installation Note**: Because local Homebrew uses the deprecated Intel `/usr/local` prefix on arm64 macOS 27 and timed out curling `raw.githubusercontent.com`, Go `1.27.5` (`darwin/arm64`) was installed cleanly from Google's official mirror (`golang.google.cn`) with SHA-256 verification into `~/.local/go` and symlinked into `~/.local/bin/go` and `~/.local/bin/gofmt`.
- **Rollback Method**:
  - Project files: `rm -rf /Users/zhenjietang/Documents/SynologyDrive/workspace/active/know-ai` (no other workspace directory was touched; no git commits or remote pushes were made).
  - Local Go toolchain (optional): `rm -rf ~/.local/go ~/.local/bin/go ~/.local/bin/gofmt`.
  - Feature-level rollback: individual retrieval/governance/abstention stages can be disabled via `PipelineConfig` flags.
