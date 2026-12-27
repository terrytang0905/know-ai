# Know AI — Enterprise Knowledge Intelligence Platform (Phase 1)

**Know AI** is an enterprise Knowledge Intelligence Platform modeled on Volcengine **veKnow**'s 4-layer architecture, implemented as a Go + Python dual-service system that runs and verifies **100% locally and offline** in Phase 1 while maintaining clean adapter interfaces for Phase 2 production infrastructure (Kafka, Qdrant, Neo4j, FastAPI, Sentence-Transformers Cross-Encoder).

## Architecture Overview

| veKnow Layer | Service & Module | Key Phase 1 Capabilities | Phase 2 Adapters |
| --- | --- | --- | --- |
| **L1. Knowledge Ingestion & Incremental Sync** | Go `services/gateway-sync` (`internal/sync`, `internal/gateway`) | `DocumentEnvelope`, `SyncEvent` (`UPSERT`/`DELETE`/`REINDEX`), idempotent dedup (`doc_id + content_hash + op`), offsets, DLQ, drift-repair `Reconciler`, HTTP Gateway (`/healthz`, `/v1/ingest`, `/v1/sync/reconcile`, `/v1/query`, `/v1/metrics`) | `KafkaEventBusStub` (`deploy/docker-compose.yml`) |
| **L2. Knowledge Compilation & Governance** | Python `services/knowledge-engine` (`know_ai/compiler`) | Structure-preserving Markdown/table chunker (preserves heading breadcrumbs & table headers), Lightweight Ontology & Graph builder (`SUPERSEDES`, `DEPENDS_ON`, `BELONGS_TO`, `REQUIRES`, `CONFLICTS_WITH`), Version Governance (`active`/`deprecated`/`expired`) & Policy Conflict Detector (`conflicted`) | `Neo4jGraphStoreAdapter` |
| **L3. Hybrid Modeling, Indexing & Reranking** | Python `services/knowledge-engine` (`know_ai/retrieval`) | CJK+English+code-aware Okapi BM25, deterministic offline Dense Vector retriever, 1-2 hop Graph retriever, RRF fusion (`k=60`), pairwise Cross-Encoder reranker, strict tenant/ACL & lifecycle filtering, per-stage latency telemetry | `QdrantVectorStoreAdapter`, `SentenceTransformersCrossEncoder` |
| **L4. Grounded Agent Output & Abstention** | Python `services/knowledge-engine` (`know_ai/generation`, `know_ai/eval`) | Inline traceable citations (`[doc_id@version §section_path]`), active policy conflict warnings, calibrated **Abstention Gate**, Golden Dataset (`v1.0.0`) strict `dev_regression` / `blind_holdout` ablation runner (`B0`..`B3`) | FastAPI adapter (`create_fastapi_app`) + LLM synthesis hook |

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for full contracts, ACL security model, telemetry schema, evaluation methodology, risks, and rollback plan.

## Repository Structure

```text
know-ai/
├── README.md
├── docs/
│   └── ARCHITECTURE.md
├── deploy/
│   └── docker-compose.yml
├── data/
│   ├── corpus_v1/                  # 21 enterprise Markdown docs, ontology.json, manifest.json
│   └── golden_dataset_v1/          # Strict dev_regression.json (21) & blind_holdout.json (14)
├── reports/
│   ├── ablation_v1.json            # Measured B0..B3 ablation metrics & per-query audit log
│   └── ablation_v1.md              # Human-readable ablation summary table
├── scripts/
│   ├── test_e2e.sh                 # Cross-service Go <-> Python E2E integration entrypoint
│   └── e2e_runner.py
└── services/
    ├── gateway-sync/               # Go 1.22+ module (know-ai/gateway-sync), stdlib-only
    │   ├── cmd/gateway/main.go
    │   ├── internal/model/
    │   ├── internal/sync/
    │   └── internal/gateway/
    └── knowledge-engine/           # Python 3.10+ package (know_ai), stdlib-only runtime
        ├── pyproject.toml
        ├── know_ai/
        └── tests/
```

## Quick-Start Commands

All Phase 1 tests and benchmarks run offline with zero external API keys or paid services.

### 1. Go Gateway & Sync Engine Tests (with Race Detector)
```bash
cd services/gateway-sync
go vet ./...
go test -v -race ./...
```

### 2. Python Knowledge Engine Tests
```bash
cd services/knowledge-engine
PYTHONPATH=. python3 -m unittest discover -s tests -v
# Or if pytest is installed:
pytest -v
```

### 3. Cross-Service Go <-> Python End-to-End Integration Test
Starts the Python Knowledge Engine and Go Gateway on ephemeral localhost ports, runs incremental ingestion, idempotent repeat-ingest dedup, dual-pass reconciliation (asserting 0 duplicate writes on pass 2), authorized/unauthorized/cross-tenant/unanswerable queries, delete propagation, and `/v1/metrics` checks:
```bash
./scripts/test_e2e.sh
```

### 4. Golden Dataset Ablation Benchmark (`B0`..`B3`)
Runs 4 controlled configurations (`B0_vector_only`, `B1_hybrid_bm25_vector`, `B2_hybrid_bm25_vector_graph`, `B3_full_veknow_pipeline`) against identical corpus & fixed metric denominators, writing reports to `reports/ablation_v1.json` and `reports/ablation_v1.md`:
```bash
cd services/knowledge-engine
PYTHONPATH=. python3 -m know_ai.eval.run_ablation
```

### 5. Manual Local Dual-Service Run
```bash
# Terminal 1: Python Knowledge Engine
cd services/knowledge-engine
PYTHONPATH=. python3 -m know_ai.server --host 127.0.0.1 --port 8001

# Terminal 2: Go Gateway & Sync Engine
cd services/gateway-sync
GATEWAY_ADDR=127.0.0.1:8080 ENGINE_BASE_URL=http://127.0.0.1:8001 go run ./cmd/gateway
```
