"""Top-level KnowledgeEngine orchestrating compilation, governance, indexing, and querying."""

from __future__ import annotations

import math
import os
import sys
import threading
import time
from typing import Any

from know_ai.compiler import (
    GraphStore,
    InMemoryGraphStore,
    MarkdownStructureParser,
    Neo4jGraphStore,
    OntologyGraphBuilder,
    VersionGovernanceEngine,
)
from know_ai.context import ContextAssembler
from know_ai.generation import (
    AnswerSynthesizer,
    DEFAULT_LLM_BASE_URL,
    DEFAULT_LLM_MODEL,
    ExtractiveSynthesizer,
    GroundedAnswerBuilder,
    OpenAICompatibleSynthesizer,
)
from know_ai.generation.synthesizer import parse_llm_timeout_from_env
from know_ai.memory import (
    InMemoryMemoryVectorStore,
    MemoryEngine,
    MemoryVectorStore,
    MilvusMemoryVectorStore,
    create_memory_vector_store_from_env,
)
from know_ai.skills import (
    InMemorySkillVectorStore,
    MilvusSkillVectorStore,
    SkillEngine,
    SkillVectorStore,
    create_skill_vector_store_from_env,
)
from know_ai.models import (
    CompiledChunk,
    DEFAULT_KB_ID,
    DocumentEnvelope,
    KnowledgeBase,
    QueryRequest,
    QueryResponse,
    _utc_now_iso,
    normalize_kb_id,
)
from know_ai.retrieval import (
    BM25Retriever,
    CrossEncoderReranker,
    DEFAULT_CROSS_ENCODER_MODEL,
    DEFAULT_EMBEDDING_MODEL,
    DeterministicCrossEncoder,
    DeterministicDenseEmbedder,
    Embedder,
    HybridRetrievalPipeline,
    InMemoryVectorStore,
    MilvusVectorStore,
    PipelineConfig,
    SentenceTransformersCrossEncoder,
    SentenceTransformersEmbedder,
    VectorStore,
)


def _env_first(*names: str, default: str = "") -> str:
    for name in names:
        val = os.environ.get(name)
        if val is not None and val.strip() != "":
            return val.strip()
    return default


def create_embedder_from_env() -> Embedder:
    """Create the configured Embedder backend ('deterministic' or 'sentence-transformers')."""
    backend = _env_first("EMBEDDER_BACKEND", "KNOW_AI_EMBEDDER_BACKEND", default="deterministic").lower()
    if backend == "deterministic":
        return DeterministicDenseEmbedder()
    if backend in {"sentence-transformers", "sentence_transformers", "e5", "semantic"}:
        model_name = _env_first(
            "EMBEDDING_MODEL",
            "KNOW_AI_EMBEDDING_MODEL",
            default=DEFAULT_EMBEDDING_MODEL,
        )
        device = _env_first("EMBEDDING_DEVICE", default="cpu")
        return SentenceTransformersEmbedder(model_name=model_name, device=device)
    raise ValueError(
        f"Unsupported EMBEDDER_BACKEND {backend!r} (expected 'deterministic' or 'sentence-transformers')"
    )


def create_vector_store_from_env(embedder: Embedder | None = None) -> VectorStore:
    """Create the configured VectorStore backend ('memory' or 'milvus')."""
    emb = embedder or create_embedder_from_env()
    backend = _env_first("VECTOR_STORE_BACKEND", "KNOW_AI_VECTOR_STORE_BACKEND", default="memory").lower()
    if backend == "memory":
        return InMemoryVectorStore(emb)
    if backend == "milvus":
        uri = _env_first("MILVUS_URI", "KNOW_AI_MILVUS_URI", default="http://127.0.0.1:19530")
        explicit_col = _env_first("MILVUS_COLLECTION", "KNOW_AI_MILVUS_COLLECTION", default="")
        if explicit_col:
            collection = explicit_col
        elif emb.dimension != 256:
            collection = f"knowai_chunks_{emb.dimension}d"
        else:
            collection = "knowai_chunks"
        token = _env_first("MILVUS_TOKEN", default="")
        metric = _env_first("MILVUS_METRIC_TYPE", default="COSINE")
        return MilvusVectorStore(
            uri=uri,
            collection_name=collection,
            embedder=emb,
            token=token,
            metric_type=metric,
        )
    raise ValueError(f"Unsupported VECTOR_STORE_BACKEND {backend!r} (expected 'memory' or 'milvus')")


def create_synthesizer_from_env() -> AnswerSynthesizer:
    """Create the configured AnswerSynthesizer backend ('extractive' or 'openai-compatible')."""
    backend = _env_first("GENERATOR_BACKEND", "KNOW_AI_GENERATOR_BACKEND", default="extractive").lower()
    if backend == "extractive":
        return ExtractiveSynthesizer()
    if backend in {"openai-compatible", "openai_compatible", "llm", "deepseek"}:
        base_url = _env_first("LLM_BASE_URL", "DEEPSEEK_BASE_URL", default=DEFAULT_LLM_BASE_URL)
        api_key = _env_first("LLM_API_KEY", "DEEPSEEK_API_KEY", default="")
        model = _env_first("LLM_MODEL", default=DEFAULT_LLM_MODEL)
        timeout_sec = parse_llm_timeout_from_env()
        return OpenAICompatibleSynthesizer(
            base_url=base_url,
            api_key=api_key,
            model=model,
            timeout_sec=timeout_sec,
        )
    raise ValueError(
        f"Unsupported GENERATOR_BACKEND {backend!r} (expected 'extractive' or 'openai-compatible')"
    )


def create_graph_store_from_env() -> GraphStore:
    """Create the configured GraphStore backend ('memory' or 'neo4j')."""
    backend = _env_first("GRAPH_STORE_BACKEND", "KNOW_AI_GRAPH_STORE_BACKEND", default="memory").lower()
    if backend == "memory":
        return InMemoryGraphStore()
    if backend == "neo4j":
        uri = _env_first("NEO4J_URI", "KNOW_AI_NEO4J_URI", default="bolt://127.0.0.1:7687")
        user = _env_first("NEO4J_USER", "KNOW_AI_NEO4J_USER", default="")
        password = _env_first("NEO4J_PASSWORD", "KNOW_AI_NEO4J_PASSWORD", default="")
        if not user and not password:
            raw_auth = _env_first("NEO4J_AUTH", default="")
            if raw_auth and raw_auth.lower() != "none" and "/" in raw_auth:
                user, password = raw_auth.split("/", 1)
        if not user and password:
            user = "neo4j"
        database = _env_first("NEO4J_DATABASE", default="") or None
        return Neo4jGraphStore(uri=uri, user=user, password=password, database=database)
    raise ValueError(f"Unsupported GRAPH_STORE_BACKEND {backend!r} (expected 'memory' or 'neo4j')")


def create_reranker_from_env() -> CrossEncoderReranker:
    """Create the configured CrossEncoderReranker backend ('deterministic' or 'cross-encoder')."""
    backend = _env_first("RERANKER_BACKEND", "KNOW_AI_RERANKER_BACKEND", default="deterministic").lower()
    if backend == "deterministic":
        return DeterministicCrossEncoder()
    if backend in {"cross-encoder", "cross_encoder"}:
        model_name = _env_first(
            "CROSS_ENCODER_MODEL",
            "KNOW_AI_CROSS_ENCODER_MODEL",
            default=DEFAULT_CROSS_ENCODER_MODEL,
        )
        device = _env_first("CROSS_ENCODER_DEVICE", default="cpu")
        return SentenceTransformersCrossEncoder(model_name=model_name, device=device)
    raise ValueError(f"Unsupported RERANKER_BACKEND {backend!r} (expected 'deterministic' or 'cross-encoder')")


def parse_abstention_threshold_from_env(default: float = 0.36) -> float:
    """Parse KNOW_AI_ABSTENTION_THRESHOLD as a finite float in [0.0, 1.0]."""
    raw = os.environ.get("KNOW_AI_ABSTENTION_THRESHOLD")
    if raw is None or raw.strip() == "":
        return default
    try:
        val = float(raw.strip())
    except ValueError as exc:
        raise ValueError(
            f"Invalid KNOW_AI_ABSTENTION_THRESHOLD {raw!r}: must be a float in [0.0, 1.0]"
        ) from exc
    if not math.isfinite(val) or val < 0.0 or val > 1.0:
        raise ValueError(
            f"Invalid KNOW_AI_ABSTENTION_THRESHOLD {raw!r}: must be in [0.0, 1.0]"
        )
    return val


class KnowledgeEngine:
    """Thread-safe veKnow-inspired 4-layer enterprise Knowledge Engine."""

    def __init__(
        self,
        *,
        embedder: Embedder | None = None,
        vector_store: VectorStore | None = None,
        graph_store: GraphStore | None = None,
        reranker: CrossEncoderReranker | None = None,
        synthesizer: AnswerSynthesizer | None = None,
        memory_vector_store: MemoryVectorStore | None = None,
        skill_vector_store: SkillVectorStore | None = None,
        reference_time: str | None = None,
        default_config: PipelineConfig | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.parser = MarkdownStructureParser()
        self.graph_store: GraphStore = graph_store or InMemoryGraphStore()
        self.ontology_builder = OntologyGraphBuilder(self.graph_store)
        self.governance = VersionGovernanceEngine(self.graph_store, reference_time=reference_time)
        self.bm25 = BM25Retriever()
        resolved_embedder = embedder or getattr(vector_store, "embedder", None) or DeterministicDenseEmbedder()
        self.embedder: Embedder = resolved_embedder
        self.vector_store: VectorStore = vector_store or InMemoryVectorStore(self.embedder)
        self.memory_vector_store: MemoryVectorStore = memory_vector_store or InMemoryMemoryVectorStore(self.embedder)
        self.memory_engine = MemoryEngine(
            embedder=self.embedder,
            vector_store=self.memory_vector_store,
            graph_store=self.graph_store,
        )
        self.skill_vector_store: SkillVectorStore = skill_vector_store or InMemorySkillVectorStore(self.embedder)
        self.skill_engine = SkillEngine(
            embedder=self.embedder,
            vector_store=self.skill_vector_store,
            graph_store=self.graph_store,
        )
        self.reranker = reranker or DeterministicCrossEncoder()
        self.synthesizer: AnswerSynthesizer = synthesizer or ExtractiveSynthesizer()
        self.default_config = default_config or PipelineConfig()
        self.pipeline = HybridRetrievalPipeline(
            bm25=self.bm25,
            vector_store=self.vector_store,
            graph_store=self.graph_store,
            reranker=self.reranker,
            config=self.default_config,
        )
        self.generator = GroundedAnswerBuilder(synthesizer=self.synthesizer)
        self.context_assembler = ContextAssembler(self)

        # Registries for idempotent upsert/delete, KBs, and reconciliation snapshots
        self._kbs: dict[tuple[str, str], KnowledgeBase] = {}
        self._docs: dict[str, DocumentEnvelope] = {}
        self._chunks: dict[str, CompiledChunk] = {}
        self._doc_chunk_ids: dict[str, list[str]] = {}
        self._write_count: int = 0
        self._noop_count: int = 0
        self._hydrated_docs: int = 0
        self._hydrated_chunks: int = 0
        self._hydrated_ontology_terms: int = 0
        self._hydrated_kbs: int = 0
        self._hydrated_memories: int = 0
        self._hydrated_skills: int = 0

    @classmethod
    def from_env(
        cls,
        *,
        reference_time: str | None = None,
        default_config: PipelineConfig | None = None,
    ) -> "KnowledgeEngine":
        """Construct a KnowledgeEngine wired to env-selected VectorStore, GraphStore, and Reranker backends."""
        if default_config is None:
            threshold = parse_abstention_threshold_from_env()
            default_config = PipelineConfig(abstention_threshold=threshold)
        embedder = create_embedder_from_env()
        vector_store = create_vector_store_from_env(embedder)
        memory_vector_store = create_memory_vector_store_from_env(embedder)
        skill_vector_store = create_skill_vector_store_from_env(embedder)
        graph_store = create_graph_store_from_env()
        reranker = create_reranker_from_env()
        synthesizer = create_synthesizer_from_env()
        engine = cls(
            embedder=embedder,
            vector_store=vector_store,
            graph_store=graph_store,
            reranker=reranker,
            synthesizer=synthesizer,
            memory_vector_store=memory_vector_store,
            skill_vector_store=skill_vector_store,
            reference_time=reference_time,
            default_config=default_config,
        )
        if (
            isinstance(vector_store, MilvusVectorStore)
            or isinstance(memory_vector_store, MilvusMemoryVectorStore)
            or isinstance(skill_vector_store, MilvusSkillVectorStore)
            or isinstance(graph_store, Neo4jGraphStore)
        ):
            counts = engine.hydrate_from_stores()
            print(
                f"[know_ai] Cold-restart hydration complete: "
                f"docs={counts['hydrated_docs']} chunks={counts['hydrated_chunks']} "
                f"ontology_terms={counts['hydrated_ontology_terms']} kbs={counts['hydrated_kbs']} "
                f"memories={counts['hydrated_memories']} skills={counts['hydrated_skills']}",
                file=sys.stderr,
                flush=True,
            )
        return engine

    def _ensure_kb_registered(self, tenant_id: str, kb_id: str = DEFAULT_KB_ID, *, persist: bool = False) -> KnowledgeBase:
        tid = tenant_id.strip()
        kid = normalize_kb_id(kb_id)
        key = (tid, kid)
        existing = self._kbs.get(key)
        if existing is not None:
            return existing
        name = "Default Knowledge Base" if kid == DEFAULT_KB_ID else kid
        desc = (
            "Auto-provisioned default tenant knowledge base space."
            if kid == DEFAULT_KB_ID
            else f"Knowledge base space {kid}."
        )
        kb = KnowledgeBase(
            kb_id=kid,
            tenant_id=tid,
            name=name,
            description=desc,
            default_acl_scopes=["public"],
        )
        self._kbs[key] = kb
        if persist:
            self.graph_store.upsert_kb(kb)
        return kb

    def _kb_summary(self, kb: KnowledgeBase) -> dict[str, Any]:
        kb_docs = [
            d for d in self._docs.values() if d.tenant_id == kb.tenant_id and (d.kb_id or DEFAULT_KB_ID) == kb.kb_id
        ]
        kb_chunks = [
            c for c in self._chunks.values() if c.tenant_id == kb.tenant_id and (c.kb_id or DEFAULT_KB_ID) == kb.kb_id
        ]
        data = kb.to_dict()
        data["doc_count"] = len(kb_docs)
        data["chunk_count"] = len(kb_chunks)
        data["lifecycle_counts"] = self.governance.summarize_statuses(kb_chunks)
        return data

    def upsert_kb(self, kb: KnowledgeBase) -> dict[str, Any]:
        """Create or update a tenant-scoped Knowledge Base space and persist it in GraphStore."""
        if not kb.tenant_id:
            raise ValueError("tenant_id is required")
        with self._lock:
            self._ensure_kb_registered(kb.tenant_id, DEFAULT_KB_ID, persist=False)
            key = (kb.tenant_id, kb.kb_id)
            existing = self._kbs.get(key)
            now = _utc_now_iso()
            if existing is not None:
                kb.created_at = existing.created_at or kb.created_at
                kb.updated_at = now
            else:
                kb.created_at = kb.created_at or now
                kb.updated_at = kb.updated_at or kb.created_at
            self._kbs[key] = kb
            self.graph_store.upsert_kb(kb)
            return self._kb_summary(kb)

    def list_kbs(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        """List Knowledge Base spaces (auto-provisioning 'default' for the tenant) with live counts."""
        with self._lock:
            if tenant_id:
                self._ensure_kb_registered(tenant_id, DEFAULT_KB_ID, persist=False)
            for doc in self._docs.values():
                if tenant_id is None or doc.tenant_id == tenant_id:
                    self._ensure_kb_registered(doc.tenant_id, DEFAULT_KB_ID, persist=False)
                    self._ensure_kb_registered(doc.tenant_id, doc.kb_id, persist=False)

            kbs = [
                kb
                for (tid, _), kb in self._kbs.items()
                if tenant_id is None or tid == tenant_id
            ]
            kbs.sort(key=lambda item: (item.tenant_id, 0 if item.kb_id == DEFAULT_KB_ID else 1, item.kb_id))
            return [self._kb_summary(kb) for kb in kbs]

    def delete_kb(self, tenant_id: str, kb_id: str) -> dict[str, Any]:
        """Cascade-delete a non-default KB and all its documents from BM25, VectorStore, and GraphStore."""
        tid = (tenant_id or "").strip()
        if not tid:
            raise ValueError("tenant_id is required")
        kid = normalize_kb_id(kb_id)
        if kid == DEFAULT_KB_ID:
            raise ValueError("Cannot delete the 'default' knowledge base")

        with self._lock:
            doc_ids = sorted(
                doc.doc_id
                for doc in self._docs.values()
                if doc.tenant_id == tid and (doc.kb_id or DEFAULT_KB_ID) == kid
            )
            deleted_doc_ids: list[str] = []
            for did in doc_ids:
                res = self.delete_document(did, tenant_id=tid)
                if res.get("status") == "deleted":
                    deleted_doc_ids.append(did)
            existed = self._kbs.pop((tid, kid), None) is not None
            self.graph_store.delete_kb(tid, kid)
            return {
                "status": "deleted" if (existed or deleted_doc_ids) else "not_found",
                "tenant_id": tid,
                "kb_id": kid,
                "deleted_doc_ids": deleted_doc_ids,
                "deleted_docs": len(deleted_doc_ids),
            }

    def hydrate_from_stores(self) -> dict[str, int]:
        """Rebuild in-memory KBs, docs, chunks, BM25, governance, and ontology aliases from persistent stores."""
        with self._lock:
            # 1. Hydrate persisted ontology terms/aliases from GraphStore
            persisted_terms = self.graph_store.load_ontology_terms()
            terms_by_tenant: dict[str, list[dict[str, Any]]] = {}
            for term in persisted_terms:
                tid = str(term.get("tenant_id") or "").strip()
                if not tid:
                    continue
                terms_by_tenant.setdefault(tid, []).append(term)
            for tid, t_terms in terms_by_tenant.items():
                self.ontology_builder.register_ontology_terms(tid, t_terms)

            # 2. Hydrate persisted KnowledgeBase spaces from GraphStore
            persisted_kbs = self.graph_store.list_kbs()
            self._kbs.clear()
            for kb in persisted_kbs:
                self._kbs[(kb.tenant_id, kb.kb_id)] = kb

            # 3. Hydrate persisted chunks & reconstruct DocumentEnvelopes from VectorStore
            all_chunks = self.vector_store.list_all_chunks()
            chunks_by_doc: dict[str, list[CompiledChunk]] = {}
            for ch in all_chunks:
                if not ch.doc_id or not ch.chunk_id:
                    continue
                chunks_by_doc.setdefault(ch.doc_id, []).append(ch)

            # Reset in-memory registries before replaying hydrated state cleanly
            self._docs.clear()
            self._chunks.clear()
            self._doc_chunk_ids.clear()
            self.bm25 = BM25Retriever()
            self.pipeline.bm25 = self.bm25
            self.governance._docs.clear()
            self.governance._chunks_by_doc.clear()

            tenants_seen: set[str] = set()
            for doc_id in sorted(chunks_by_doc.keys()):
                doc_chunks = sorted(chunks_by_doc[doc_id], key=lambda c: c.chunk_id)
                first = doc_chunks[0]
                meta = dict(first.metadata or {})
                source = first.source or str(meta.get("source") or "persisted")
                kb_id = normalize_kb_id(first.kb_id or str(meta.get("kb_id") or DEFAULT_KB_ID))
                raw_content = "\n\n".join(c.text for c in doc_chunks)
                envelope = DocumentEnvelope(
                    doc_id=first.doc_id,
                    doc_family=first.doc_family,
                    source=source,
                    tenant_id=first.tenant_id,
                    kb_id=kb_id,
                    source_format=str(meta.get("source_format") or ""),
                    acl_scopes=list(first.acl_scopes),
                    version=first.version,
                    effective_at=first.effective_at,
                    expires_at=first.expires_at,
                    content_hash=first.content_hash,
                    raw_content=raw_content,
                    metadata=meta,
                )
                self._ensure_kb_registered(envelope.tenant_id, DEFAULT_KB_ID, persist=False)
                self._ensure_kb_registered(envelope.tenant_id, envelope.kb_id, persist=False)
                self._docs[doc_id] = envelope
                self._doc_chunk_ids[doc_id] = [c.chunk_id for c in doc_chunks]
                for ch in doc_chunks:
                    ch.kb_id = kb_id
                    self._chunks[ch.chunk_id] = ch
                self.governance._docs[doc_id] = envelope
                self.governance._chunks_by_doc[doc_id] = doc_chunks
                self.bm25.upsert_chunks(doc_chunks)
                tenants_seen.add(envelope.tenant_id)

            for tid in sorted(tenants_seen):
                self.governance.recompute_tenant(tid)

            self._hydrated_docs = len(self._docs)
            self._hydrated_chunks = len(self._chunks)
            self._hydrated_ontology_terms = len(persisted_terms)
            self._hydrated_kbs = len(persisted_kbs)
            self._hydrated_memories = self.memory_engine.hydrate_from_stores()
            self._hydrated_skills = self.skill_engine.hydrate_from_stores()
            return self.hydration_status()

    def hydration_status(self) -> dict[str, int]:
        with self._lock:
            return {
                "hydrated_docs": self._hydrated_docs,
                "hydrated_chunks": self._hydrated_chunks,
                "hydrated_ontology_terms": self._hydrated_ontology_terms,
                "hydrated_kbs": self._hydrated_kbs,
                "hydrated_memories": self._hydrated_memories,
                "hydrated_skills": self._hydrated_skills,
            }

    def close(self) -> None:
        with self._lock:
            self.skill_engine.close()
            self.memory_engine.close()
            self.vector_store.close()
            self.graph_store.close()

    def register_ontology(self, tenant_id: str, terms: list[dict[str, Any]]) -> None:
        with self._lock:
            self.ontology_builder.register_ontology_terms(tenant_id, terms)

    def _snapshot_tenant_governance(self, tenant_id: str) -> dict[str, tuple[str | None, tuple[str, ...]]]:
        snap: dict[str, tuple[str | None, tuple[str, ...]]] = {}
        for doc_id, doc in self._docs.items():
            if doc.tenant_id == tenant_id:
                snap[doc_id] = (
                    self.governance.get_document_status(doc_id),
                    tuple(self.governance.get_conflicts(doc_id)),
                )
        return snap

    def _sync_governance_updates(
        self,
        tenant_id: str,
        before: dict[str, tuple[str | None, tuple[str, ...]]],
        exclude_doc_id: str | None = None,
    ) -> None:
        """Re-upsert any sibling documents whose lifecycle/conflict metadata changed during governance."""
        for doc_id, doc in self._docs.items():
            if doc.tenant_id != tenant_id or doc_id == exclude_doc_id:
                continue
            cur = (
                self.governance.get_document_status(doc_id),
                tuple(self.governance.get_conflicts(doc_id)),
            )
            if before.get(doc_id) != cur:
                cids = self._doc_chunk_ids.get(doc_id, [])
                affected = [self._chunks[cid] for cid in cids if cid in self._chunks]
                if affected:
                    self.vector_store.upsert_chunks(affected)

    def compile_upsert(self, envelope: DocumentEnvelope) -> dict[str, Any]:
        """Idempotently compile, govern, and index a document envelope."""
        if not envelope.doc_id:
            raise ValueError("doc_id is required")
        if not envelope.tenant_id:
            raise ValueError("tenant_id is required")

        with self._lock:
            self._ensure_kb_registered(envelope.tenant_id, DEFAULT_KB_ID, persist=False)
            if envelope.kb_id != DEFAULT_KB_ID and (envelope.tenant_id, envelope.kb_id) not in self._kbs:
                self._ensure_kb_registered(envelope.tenant_id, envelope.kb_id, persist=True)

            existing = self._docs.get(envelope.doc_id)
            if (
                existing is not None
                and existing.content_hash == envelope.content_hash
                and existing.tenant_id == envelope.tenant_id
                and existing.kb_id == envelope.kb_id
                and existing.acl_scopes == envelope.acl_scopes
                and existing.version == envelope.version
                and existing.doc_family == envelope.doc_family
                and existing.effective_at == envelope.effective_at
                and existing.expires_at == envelope.expires_at
            ):
                self._noop_count += 1
                return {
                    "status": "unchanged",
                    "doc_id": envelope.doc_id,
                    "kb_id": envelope.kb_id,
                    "content_hash": envelope.content_hash,
                    "chunk_count": len(self._doc_chunk_ids.get(envelope.doc_id, [])),
                    "lifecycle_status": self.governance.get_document_status(envelope.doc_id) or "active",
                }

            before_gov = self._snapshot_tenant_governance(envelope.tenant_id)

            # Parse/validate before mutating indexes so malformed uploads never delete prior state
            chunks = self.parser.compile_document(envelope)

            # Remove previous version of same doc_id if replacing in-place
            if existing is not None:
                self._remove_doc_indexes(existing.tenant_id, existing.doc_id)

            entities = self.ontology_builder.index_document(envelope, chunks)
            self._docs[envelope.doc_id] = envelope
            self._doc_chunk_ids[envelope.doc_id] = [c.chunk_id for c in chunks]
            for ch in chunks:
                self._chunks[ch.chunk_id] = ch

            # Recompute version lifecycle & conflicts across tenant
            self.governance.register_document(envelope, chunks)

            # Index in BM25 & Vector stores (plus propagate any lifecycle/conflict changes to sibling docs)
            self.bm25.upsert_chunks(chunks)
            self.vector_store.upsert_chunks(chunks)
            self._sync_governance_updates(envelope.tenant_id, before_gov, exclude_doc_id=envelope.doc_id)
            self._write_count += 1

            return {
                "status": "upserted",
                "doc_id": envelope.doc_id,
                "kb_id": envelope.kb_id,
                "content_hash": envelope.content_hash,
                "chunk_count": len(chunks),
                "entities": entities,
                "lifecycle_status": self.governance.get_document_status(envelope.doc_id) or "active",
                "conflict_doc_ids": self.governance.get_conflicts(envelope.doc_id),
            }

    def delete_document(self, doc_id: str, tenant_id: str | None = None) -> dict[str, Any]:
        """Idempotently delete a document from all indexes and persistent stores."""
        if not doc_id:
            raise ValueError("doc_id is required")
        with self._lock:
            existing = self._docs.get(doc_id)
            if existing is None:
                if tenant_id:
                    had_persisted = False
                    count_fn = getattr(self.vector_store, "count_chunks", None)
                    if callable(count_fn):
                        try:
                            had_persisted = int(count_fn(tenant_id=tenant_id, doc_id=doc_id)) > 0
                        except Exception:
                            had_persisted = False
                    self.vector_store.delete_doc(tenant_id, doc_id)
                    self.graph_store.delete_doc(tenant_id, doc_id)
                    if had_persisted:
                        self._write_count += 1
                        return {"status": "deleted", "doc_id": doc_id, "persisted_only": True}
                self._noop_count += 1
                return {"status": "not_found", "doc_id": doc_id}
            if tenant_id and existing.tenant_id != tenant_id:
                raise PermissionError(f"Tenant mismatch for delete of {doc_id}")

            doc_tenant = existing.tenant_id
            before_gov = self._snapshot_tenant_governance(doc_tenant)

            self._remove_doc_indexes(doc_tenant, doc_id)
            del self._docs[doc_id]
            self.governance.remove_document(doc_id)
            self._sync_governance_updates(doc_tenant, before_gov)
            self._write_count += 1
            return {"status": "deleted", "doc_id": doc_id}

    def _remove_doc_indexes(self, tenant_id: str, doc_id: str) -> None:
        self.bm25.delete_document(doc_id)
        self.vector_store.delete_document(doc_id, tenant_id=tenant_id)
        self.graph_store.delete_document(tenant_id, doc_id)
        for cid in self._doc_chunk_ids.pop(doc_id, []):
            self._chunks.pop(cid, None)

    def query(self, req: QueryRequest, config: PipelineConfig | None = None) -> QueryResponse:
        if not req.query:
            raise ValueError("query is required")
        if not req.tenant_id:
            raise ValueError("tenant_id is required")

        with self._lock:
            cfg = config or (
                PipelineConfig.from_dict(req.pipeline_config, base=self.default_config)
                if req.pipeline_config
                else self.default_config
            )
            retrieved, latency = self.pipeline.retrieve(req, self._chunks, config=cfg)

            t0 = time.perf_counter()
            q_entities = self.graph_store.resolve_entities(req.tenant_id, req.query)
            gen = self.generator.build_with_metadata(
                req,
                retrieved,
                cfg,
                term_idf_fn=self.bm25.term_idf,
                query_entities=q_entities,
            )
            latency.generation_ms = (time.perf_counter() - t0) * 1000.0
            latency.total_ms = latency.total_ms + latency.generation_ms

            return QueryResponse(
                query=req.query,
                answer=gen.answer,
                abstained=gen.abstained,
                abstention_reason=gen.abstention_reason,
                confidence=gen.confidence,
                citations=gen.citations,
                conflict_warnings=gen.conflict_warnings,
                retrieved_chunks=[rc.to_dict() for rc in retrieved],
                latency_ms=latency,
                generation_mode=gen.generation_mode,
                generator_model=gen.generator_model,
                fallback_reason=gen.fallback_reason,
            )

    def list_documents(
        self,
        tenant_id: str | None = None,
        *,
        kb_id: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        norm_kb = normalize_kb_id(kb_id) if kb_id is not None and kb_id.strip() != "" else None
        norm_status = status.strip().lower() if status and status.strip() else None
        with self._lock:
            items = []
            for doc in self._docs.values():
                if tenant_id and doc.tenant_id != tenant_id:
                    continue
                doc_kb = doc.kb_id or DEFAULT_KB_ID
                if norm_kb is not None and doc_kb != norm_kb:
                    continue
                lifecycle = self.governance.get_document_status(doc.doc_id) or "active"
                if norm_status and norm_status != "all" and lifecycle != norm_status:
                    continue
                items.append(
                    {
                        "doc_id": doc.doc_id,
                        "doc_family": doc.doc_family,
                        "tenant_id": doc.tenant_id,
                        "kb_id": doc_kb,
                        "source": doc.source,
                        "source_format": doc.source_format or str(doc.metadata.get("source_format") or "md"),
                        "effective_at": doc.effective_at,
                        "expires_at": doc.expires_at,
                        "version": doc.version,
                        "content_hash": doc.content_hash,
                        "chunk_count": len(self._doc_chunk_ids.get(doc.doc_id, [])),
                        "acl_scopes": list(doc.acl_scopes),
                        "lifecycle_status": lifecycle,
                        "conflict_doc_ids": self.governance.get_conflicts(doc.doc_id),
                    }
                )
            items.sort(key=lambda d: d["doc_id"])
            return items

    def backend_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "embedder": self.embedder.backend_info(),
                "vector_store": self.vector_store.backend_info(),
                "memory_store": self.memory_engine.vector_store.backend_info(),
                "skill_store": self.skill_engine.vector_store.backend_info(),
                "graph_store": self.graph_store.backend_info(),
                "reranker": self.reranker.backend_info(),
                "generator": self.synthesizer.backend_info(),
            }

    def stats(self, tenant_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            if tenant_id:
                docs = [d for d in self._docs.values() if d.tenant_id == tenant_id]
                chunks = [c for c in self._chunks.values() if c.tenant_id == tenant_id]
            else:
                docs = list(self._docs.values())
                chunks = list(self._chunks.values())
            return {
                "documents": len(docs),
                "chunks": len(chunks),
                "write_count": self._write_count,
                "noop_count": self._noop_count,
                "hydrated_docs": self._hydrated_docs,
                "hydrated_chunks": self._hydrated_chunks,
                "hydrated_ontology_terms": self._hydrated_ontology_terms,
                "hydrated_kbs": self._hydrated_kbs,
                "hydrated_memories": self._hydrated_memories,
                "hydrated_skills": self._hydrated_skills,
                "lifecycle_counts": self.governance.summarize_statuses(chunks),
                "graph": self.graph_store.stats(tenant_id=tenant_id),
                "backends": self.backend_status(),
            }

    def overview(self, tenant_id: str | None = None) -> dict[str, Any]:
        """Read-only corpus, lifecycle, backend, and graph preview snapshot for Phase 2B Web Console."""
        with self._lock:
            docs = self.list_documents(tenant_id=tenant_id)
            chunks = [
                c
                for c in self._chunks.values()
                if tenant_id is None or c.tenant_id == tenant_id
            ]
            graph_preview = self.graph_store.preview_graph(tenant_id=tenant_id)
            hydration = self.hydration_status()
            return {
                "service": "knowledge-engine",
                "tenant_id": tenant_id,
                "backends": self.backend_status(),
                "hydrated_docs": hydration["hydrated_docs"],
                "hydrated_chunks": hydration["hydrated_chunks"],
                "hydrated_ontology_terms": hydration["hydrated_ontology_terms"],
                "hydrated_kbs": hydration["hydrated_kbs"],
                "hydrated_memories": hydration["hydrated_memories"],
                "hydrated_skills": hydration["hydrated_skills"],
                "hydration": hydration,
                "corpus": {
                    "documents": len(docs),
                    "chunks": len(chunks),
                    "write_count": self._write_count,
                    "noop_count": self._noop_count,
                    "hydrated_docs": hydration["hydrated_docs"],
                    "hydrated_chunks": hydration["hydrated_chunks"],
                    "hydrated_ontology_terms": hydration["hydrated_ontology_terms"],
                    "document_list": docs,
                },
                "lifecycle_counts": self.governance.summarize_statuses(chunks),
                "graph": {
                    "stats": self.graph_store.stats(tenant_id=tenant_id),
                    "nodes": graph_preview.get("nodes", []),
                    "edges": graph_preview.get("edges", []),
                },
            }
