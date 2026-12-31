# Know AI — Enterprise Unified Context Platform (Knowledge + Memory + Skills)

**Know AI** is an enterprise Unified Context Platform modeled on Volcengine **veKnow**'s 4-layer architecture and extended into a three-pillar Agent Context OS (**Knowledge Bases + Layered Agent Memory + ACL-Gated Skills**), implemented as a Go + Python dual-service system with a 7-view Vite + React + TypeScript Web Console (`apps/web`).

- **Phase 1 Offline Mode (Default)**: Zero external dependencies (`EVENT_BUS_BACKEND=memory`, `VECTOR_STORE_BACKEND=memory`, `GRAPH_STORE_BACKEND=memory`, `RERANKER_BACKEND=deterministic`) for fast, deterministic CI, unit tests, E2E, and Golden Dataset ablations.
- **Phase 2A Production Stack (Switchable)**: Real **Apache Kafka (KRaft)** incremental event bus with consumer groups and DLQ, **Milvus Standalone** vector store (`COSINE` index, strict tenant/ACL/lifecycle filters), and **Neo4j Community** graph store (Cypher 1–2 hop traversal & tenant-scoped constraints), orchestrated via `deploy/docker-compose.yml`.
- **Phase 2B Neural Cross-Encoder & Web Console**: Real neural Cross-Encoder (`RERANKER_BACKEND=cross-encoder`, `CROSS_ENCODER_MODEL=cross-encoder/ms-marco-MiniLM-L-6-v2`) evaluated across `B0..B4` on Golden Dataset v1 (`reports/ablation_v2.{json,md}`).
- **Wave 2A/2B Production Hardening**: Cold-restart auto-hydration across Milvus, Neo4j (`:OntologyTerm` persistence), Python `KnowledgeEngine`, and Go `IndexState`; stdlib HS256 JWT authentication & strict RBAC/ACL hardening (eliminating wildcard `"*"` bypasses); real multilingual semantic embeddings (`EMBEDDER_BACKEND=sentence-transformers`, `EMBEDDING_MODEL=intfloat/multilingual-e5-small`, 384d) benchmarked across `B0..B7` (`reports/ablation_v3.{json,md}`); and OpenAI-compatible Grounded LLM synthesis (`GENERATOR_BACKEND=openai-compatible`, e.g. `LLM_MODEL=deepseek-flash`) protected by an Abstention-first post-generation citation verification guardrail with automatic extractive fallback.
- **Phase 3A/3B/3C Unified Context Platform**:
  - **Multi-KB Spaces & Real Document Upload (3A)**: Tenant-scoped Knowledge Base spaces (`/v1/kbs*`), `.md`/`.txt`/`.csv` (header-preserved table chunking)/`.json` ingestion routed through the real EventBus, Neo4j `:KnowledgeBase` persistence, cascade deletion, and KB-scoped hybrid retrieval.
  - **Layered Agent Memory Engine (3B)**: Strictly `(tenant_id, user_id)` JWT `sub`-isolated `episodic`/`semantic`/`profile` memories (`/v1/memories*`) stored in dedicated Milvus `knowai_memories` & Neo4j `:Memory` nodes with idempotent dedup, canonical `memory_key` preference superseding, hybrid lexical + vector + exponential recency decay + importance search, TTL expiration + episodic rollup consolidation, explicit forgetting, and offline benchmark (`reports/memory_eval_v1.{json,md}`).
  - **Skill Registry (`SKILL.md`), ACL-Filtered Intent Router & Unified Context Assembler (3C)**: Data-only `SKILL.md` registry (`/v1/skills*`) persisted in dedicated Milvus `knowai_skills` & Neo4j `:Skill` nodes with trigger + lexical + vector routing and an abstention gate, plus `/v1/context/assemble` orchestrating Knowledge + Memory + Skills under strict deterministic `token_budget` enforcement (`reports/skill_eval_v1.{json,md}`), surfaced across a **7-view Web Console**.

## Architecture Overview

| veKnow Layer | Service & Module | Phase 1 Default (Offline) | Phase 2A / 2B Production Adapters |
| --- | --- | --- | --- |
| **L1. Knowledge Ingestion & Incremental Sync** | Go `services/gateway-sync` (`internal/sync`, `internal/gateway`) | `MemoryEventBus`, `Reconciler`, HTTP Gateway (`/healthz`, `/v1/ingest`, `/v1/sync/reconcile`, `/v1/ontology`, `/v1/query`, `/v1/metrics`, `/v1/admin/overview`, `/v1/corpus/overview`, `/v1/corpus/samples`, `/v1/eval/ablations`) | `KafkaEventBus` (`segmentio/kafka-go`, topics `knowai.docs.sync` + `knowai.docs.dlq`, consumer groups, idempotent dedup, configurable `CORS_ALLOWED_ORIGINS`) |
| **L2. Knowledge Compilation & Governance** | Python `services/knowledge-engine` (`know_ai/compiler`) | `MarkdownStructureParser`, `OntologyGraphBuilder`, `VersionGovernanceEngine`, `InMemoryGraphStore` | `Neo4jGraphStore` (`neo4j` driver, unique `Entity`/`Chunk` constraints, idempotent `upsert_doc_graph`, Cypher 1–2 hop expansion) |
| **L3. Hybrid Modeling, Indexing & Reranking** | Python `services/knowledge-engine` (`know_ai/retrieval`) | `BM25Retriever`, `DeterministicDenseEmbedder`, `InMemoryVectorStore`, `GraphRetriever`, RRF (`k=60`), `DeterministicCrossEncoder` | `MilvusVectorStore` (`pymilvus` `MilvusClient`, `COSINE` `FLAT` index, `Strong` consistency) + `SentenceTransformersCrossEncoder` (`cross-encoder/ms-marco-MiniLM-L-6-v2`) |
| **L4. Grounded Output, Eval & Web Console** | Python `know_ai/generation`, `know_ai/eval` + `apps/web` | Inline citations (`[doc_id@version §section_path]`), conflict warnings, Abstention Gate, Golden Dataset (`v1.0.0`) `B0..B3` ablation | `B0..B4` neural ablation (`--include-neural`), `/internal/eval/ablations`, and 4-view React/Vite Web Console (`apps/web`) |

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for full contracts, environment variable reference, ACL security model, telemetry schema, evaluation methodology, risks, and rollback plan.

## Repository Structure

```text
know-ai/
├── README.md
├── docs/
│   └── ARCHITECTURE.md
├── deploy/
│   ├── docker-compose.yml          # Kafka (KRaft) + Milvus Standalone (etcd/minio/milvus) + Neo4j Community + app profile
│   └── .env.example                # Local dev placeholder env vars (never commit secrets)
├── apps/
│   └── web/                        # Vite + React + TypeScript 4-view Debugging & Evaluation Console (pnpm)
├── data/
│   ├── corpus_v1/                  # 21 enterprise Markdown docs, ontology.json, manifest.json
│   └── golden_dataset_v1/          # Strict dev_regression.json (21) & blind_holdout.json (14)
├── reports/
│   ├── ablation_v1.{json,md}       # Phase 1 B0..B3 offline ablation
│   ├── ablation_v2.{json,md}       # Phase 2B B0..B4 ablation with neural ms-marco-MiniLM-L-6-v2
│   ├── phase2a_report.md           # Phase 2A report
│   ├── phase2b_report.md           # Phase 2B report
│   └── screenshots/                # Real-browser Web Console screenshots
├── scripts/
│   ├── test_e2e.sh                 # Phase 1 offline Go <-> Python E2E
│   ├── test_live_infra.sh          # Phase 2A live Docker (Kafka + Milvus + Neo4j) E2E
│   └── test_web_e2e.mjs            # Phase 2B real Chrome headless E2E across all 4 console views
└── services/
    ├── gateway-sync/               # Go 1.22+ module (know-ai/gateway-sync) + segmentio/kafka-go
    └── knowledge-engine/           # Python 3.10+ package (know_ai), optional [infra,rerank,dev]
```

## Quick-Start Commands

### 0. Setup Isolated Environments
```bash
# Python venv (infra + neural rerank + dev)
cd services/knowledge-engine
uv venv --python python3 .venv
uv pip install --python .venv/bin/python -e ".[infra,rerank,dev]"

# Web Console (pnpm)
cd ../../apps/web
pnpm install
```

### 1. Go Gateway & Sync Engine Tests (with Race Detector)
```bash
cd services/gateway-sync
go vet ./...
go test -count=1 -v -race ./...
```

### 2. Python Knowledge Engine Tests (including Neural Cross-Encoder)
```bash
cd services/knowledge-engine
HF_ENDPOINT=https://hf-mirror.com .venv/bin/pytest -v
.venv/bin/python -m unittest discover -s tests -v
```

### 3. Golden Dataset Ablations (`B0..B3` Offline & `B0..B4` Neural)
```bash
cd services/knowledge-engine
# Fast offline B0..B3 -> reports/ablation_v1.{json,md}
PYTHONPATH=. .venv/bin/python -m know_ai.eval.run_ablation

# Full B0..B4 with cross-encoder/ms-marco-MiniLM-L-6-v2 -> reports/ablation_v2.{json,md}
HF_ENDPOINT=https://hf-mirror.com PYTHONPATH=. .venv/bin/python -m know_ai.eval.run_ablation --include-neural

# Full Wave 2B B0..B7 with intfloat/multilingual-e5-small (384d) + neural Cross-Encoder -> reports/ablation_v3.{json,md}
HF_ENDPOINT=https://hf-mirror.com PYTHONPATH=. .venv/bin/python -m know_ai.eval.run_ablation --include-semantic --include-neural

# Phase 3B Layered Memory benchmark -> reports/memory_eval_v1.{json,md}
PYTHONPATH=. .venv/bin/python -m know_ai.eval.run_memory_eval

# Phase 3C Skill Routing & Context Assembly benchmark -> reports/skill_eval_v1.{json,md}
PYTHONPATH=. .venv/bin/python -m know_ai.eval.run_skill_eval
```

### 4. End-to-End Verification Suites
```bash
# Phase 1 offline memory E2E
./scripts/test_e2e.sh

# Phase 2A live Docker Kafka + Milvus + Neo4j E2E
./scripts/test_live_infra.sh

# Phase 2B Web Console typecheck, build, and real Chrome E2E (with screenshots)
cd apps/web && pnpm run typecheck && pnpm run build
cd ../.. && node scripts/test_web_e2e.mjs
```

### 5. Running the Web Console Locally
```bash
# Terminal 1: Python Knowledge Engine (optional: RERANKER_BACKEND=cross-encoder)
cd services/knowledge-engine
PYTHONPATH=. .venv/bin/python -m know_ai.server --host 127.0.0.1 --port 8001 --reference-time 2026-06-01T00:00:00Z

# Terminal 2: Go Gateway
cd services/gateway-sync
GATEWAY_ADDR=127.0.0.1:8080 ENGINE_BASE_URL=http://127.0.0.1:8001 go run ./cmd/gateway

# Terminal 3: Web Console (proxies /v1 and /healthz to 127.0.0.1:8080)
cd apps/web
pnpm run dev
```

### 6. Turnkey Containerized Deployment (Full Stack via Docker Compose)
Start the entire production-adapter stack (`etcd`, `minio`, `milvus`, `neo4j`, `kafka`, `kafka-init`, `knowledge-engine`, `gateway-sync`, and Nginx-served `web`) with a single command:
```bash
# Build and start all services (binds to 127.0.0.1 by default; set BIND_HOST=0.0.0.0 for LAN/VM demos)
docker compose -f deploy/docker-compose.yml --profile app up -d --build

# Verify all 8 running services reach healthy (plus kafka-init Exited 0)
docker compose -f deploy/docker-compose.yml --profile app ps -a

# Open the Web Debugging & Evaluation Console (Nginx reverse-proxies /v1/ and /healthz to gateway-sync)
open http://127.0.0.1:4173
```

Optional overrides (via `deploy/.env` copied from `deploy/.env.example`, or inline env vars):
- `DOCKER_LIBRARY_MIRROR=docker.io/library` / `DOCKER_HUB_MIRROR=docker.io` — base and Docker Hub infra images default to `docker.m.daocloud.io/library` and `docker.m.daocloud.io` so China networks build and pull out of the box without `auth.docker.io` timeouts; overseas users can switch to `docker.io/library` and `docker.io` if desired.
- `BIND_HOST=0.0.0.0` / `WEB_PORT=4173` — expose to LAN/VM hosts.
- `CORS_ALLOWED_ORIGINS=https://knowai.prod.internal` — allow additional non-localhost browser origins.
- `KNOW_AI_ABSTENTION_THRESHOLD=0.36` — tune the Abstention Gate confidence threshold (`[0.0, 1.0]`).
- `KNOW_AI_EXTRAS=infra,rerank` + `RERANKER_BACKEND=cross-encoder` — bake neural `sentence-transformers` into `knowledge-engine`.
- `EMBEDDER_BACKEND=sentence-transformers` + `EMBEDDING_MODEL=intfloat/multilingual-e5-small` — enable 384-dim multilingual semantic embeddings (requires `KNOW_AI_EXTRAS=infra,rerank`).
- `GENERATOR_BACKEND=openai-compatible` + `LLM_BASE_URL=https://api.deepseek.com/v1` + `LLM_MODEL=deepseek-flash` + `LLM_API_KEY=<secret>` (or `DEEPSEEK_API_KEY`) — enable citation-verified grounded LLM synthesis with automatic extractive fallback.
- `AUTH_MODE=jwt` / `JWT_SECRET` / `JWT_ISSUER` / `ENABLE_DEV_AUTH_TOKEN=false` / `ENABLE_DEV_SAMPLES=false` — production HS256 JWT authentication and RBAC controls.

To stop or reset the containerized stack:
```bash
# Stop containers (preserve data volumes)
docker compose -f deploy/docker-compose.yml --profile app down

# Full teardown including Kafka/Milvus/Neo4j volumes
docker compose -f deploy/docker-compose.yml --profile app down -v
```

### 7. Managing Local Infrastructure Only (Host-Run App Services)
```bash
docker compose -f deploy/docker-compose.yml up -d kafka kafka-init etcd minio milvus neo4j
docker compose -f deploy/docker-compose.yml down -v
```
