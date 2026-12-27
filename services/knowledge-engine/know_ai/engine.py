"""Top-level KnowledgeEngine orchestrating compilation, governance, indexing, and querying."""

from __future__ import annotations

import threading
import time
from typing import Any

from know_ai.compiler import (
    InMemoryGraphStore,
    MarkdownStructureParser,
    OntologyGraphBuilder,
    VersionGovernanceEngine,
)
from know_ai.generation import GroundedAnswerBuilder
from know_ai.models import CompiledChunk, DocumentEnvelope, QueryRequest, QueryResponse
from know_ai.retrieval import (
    BM25Retriever,
    CrossEncoderReranker,
    DeterministicCrossEncoder,
    DeterministicDenseEmbedder,
    Embedder,
    HybridRetrievalPipeline,
    InMemoryVectorStore,
    PipelineConfig,
    VectorStore,
)


class KnowledgeEngine:
    """Thread-safe veKnow-inspired 4-layer enterprise Knowledge Engine."""

    def __init__(
        self,
        *,
        embedder: Embedder | None = None,
        vector_store: VectorStore | None = None,
        reranker: CrossEncoderReranker | None = None,
        reference_time: str | None = None,
        default_config: PipelineConfig | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.parser = MarkdownStructureParser()
        self.graph_store = InMemoryGraphStore()
        self.ontology_builder = OntologyGraphBuilder(self.graph_store)
        self.governance = VersionGovernanceEngine(self.graph_store, reference_time=reference_time)
        self.bm25 = BM25Retriever()
        self.vector_store = vector_store or InMemoryVectorStore(embedder or DeterministicDenseEmbedder())
        self.reranker = reranker or DeterministicCrossEncoder()
        self.pipeline = HybridRetrievalPipeline(
            bm25=self.bm25,
            vector_store=self.vector_store,
            graph_store=self.graph_store,
            reranker=self.reranker,
        )
        self.generator = GroundedAnswerBuilder()
        self.default_config = default_config or PipelineConfig()

        # Registries for idempotent upsert/delete and reconciliation snapshots
        self._docs: dict[str, DocumentEnvelope] = {}
        self._chunks: dict[str, CompiledChunk] = {}
        self._doc_chunk_ids: dict[str, list[str]] = {}
        self._write_count: int = 0
        self._noop_count: int = 0

    def register_ontology(self, tenant_id: str, terms: list[dict[str, Any]]) -> None:
        with self._lock:
            self.ontology_builder.register_ontology_terms(tenant_id, terms)

    def compile_upsert(self, envelope: DocumentEnvelope) -> dict[str, Any]:
        """Idempotently compile, govern, and index a document envelope."""
        if not envelope.doc_id:
            raise ValueError("doc_id is required")
        if not envelope.tenant_id:
            raise ValueError("tenant_id is required")

        with self._lock:
            existing = self._docs.get(envelope.doc_id)
            if (
                existing is not None
                and existing.content_hash == envelope.content_hash
                and existing.tenant_id == envelope.tenant_id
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
                    "content_hash": envelope.content_hash,
                    "chunk_count": len(self._doc_chunk_ids.get(envelope.doc_id, [])),
                    "lifecycle_status": self.governance.get_document_status(envelope.doc_id) or "active",
                }

            # Remove previous version of same doc_id if replacing in-place
            if existing is not None:
                self._remove_doc_indexes(existing.tenant_id, existing.doc_id)

            chunks = self.parser.compile_document(envelope)
            entities = self.ontology_builder.index_document(envelope, chunks)
            self._docs[envelope.doc_id] = envelope
            self._doc_chunk_ids[envelope.doc_id] = [c.chunk_id for c in chunks]
            for ch in chunks:
                self._chunks[ch.chunk_id] = ch

            # Recompute version lifecycle & conflicts across tenant
            self.governance.register_document(envelope, chunks)

            # Index in BM25 & Vector stores
            self.bm25.upsert_chunks(chunks)
            self.vector_store.upsert_chunks(chunks)
            self._write_count += 1

            return {
                "status": "upserted",
                "doc_id": envelope.doc_id,
                "content_hash": envelope.content_hash,
                "chunk_count": len(chunks),
                "entities": entities,
                "lifecycle_status": self.governance.get_document_status(envelope.doc_id) or "active",
                "conflict_doc_ids": self.governance.get_conflicts(envelope.doc_id),
            }

    def delete_document(self, doc_id: str, tenant_id: str | None = None) -> dict[str, Any]:
        """Idempotently delete a document from all indexes and graph store."""
        if not doc_id:
            raise ValueError("doc_id is required")
        with self._lock:
            existing = self._docs.get(doc_id)
            if existing is None:
                self._noop_count += 1
                return {"status": "not_found", "doc_id": doc_id}
            if tenant_id and existing.tenant_id != tenant_id:
                raise PermissionError(f"Tenant mismatch for delete of {doc_id}")

            self._remove_doc_indexes(existing.tenant_id, doc_id)
            del self._docs[doc_id]
            self.governance.remove_document(doc_id)
            self._write_count += 1
            return {"status": "deleted", "doc_id": doc_id}

    def _remove_doc_indexes(self, tenant_id: str, doc_id: str) -> None:
        self.bm25.delete_document(doc_id)
        self.vector_store.delete_document(doc_id)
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
                PipelineConfig.from_dict(req.pipeline_config) if req.pipeline_config else self.default_config
            )
            retrieved, latency = self.pipeline.retrieve(req, self._chunks, config=cfg)

            t0 = time.perf_counter()
            q_entities = self.graph_store.resolve_entities(req.tenant_id, req.query)
            answer, abstained, reason, confidence, citations, warnings = self.generator.build(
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
                answer=answer,
                abstained=abstained,
                abstention_reason=reason,
                confidence=confidence,
                citations=citations,
                conflict_warnings=warnings,
                retrieved_chunks=[rc.to_dict() for rc in retrieved],
                latency_ms=latency,
            )

    def list_documents(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            items = []
            for doc in self._docs.values():
                if tenant_id and doc.tenant_id != tenant_id:
                    continue
                items.append(
                    {
                        "doc_id": doc.doc_id,
                        "doc_family": doc.doc_family,
                        "tenant_id": doc.tenant_id,
                        "version": doc.version,
                        "content_hash": doc.content_hash,
                        "lifecycle_status": self.governance.get_document_status(doc.doc_id) or "active",
                        "conflict_doc_ids": self.governance.get_conflicts(doc.doc_id),
                    }
                )
            items.sort(key=lambda d: d["doc_id"])
            return items

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "documents": len(self._docs),
                "chunks": len(self._chunks),
                "write_count": self._write_count,
                "noop_count": self._noop_count,
                "lifecycle_counts": self.governance.summarize_statuses(self._chunks.values()),
                "graph": self.graph_store.stats(),
            }
