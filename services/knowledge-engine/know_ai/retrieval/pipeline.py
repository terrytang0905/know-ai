"""Hybrid retrieval pipeline: ACL/Lifecycle filter, 3-way retrieval, RRF fusion, reranking."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import time
from typing import Any, Callable

from know_ai.compiler.ontology import GraphStore
from know_ai.models import CompiledChunk, LatencyBreakdown, QueryRequest, RetrievedChunk, is_expired_at
from know_ai.retrieval.bm25 import BM25Retriever
from know_ai.retrieval.graph import GraphRetriever
from know_ai.retrieval.reranker import CrossEncoderReranker, DeterministicCrossEncoder
from know_ai.retrieval.vector import VectorStore


@dataclass
class PipelineConfig:
    """Controlled pipeline configuration supporting B0-B3 ablations."""

    enable_bm25: bool = True
    enable_vector: bool = True
    enable_graph: bool = True
    enable_version_governance: bool = True
    enable_reranker: bool = True
    enable_abstention_gate: bool = True
    rrf_k: int = 60
    bm25_weight: float = 1.0
    vector_weight: float = 1.0
    graph_weight: float = 0.95
    candidate_pool_size: int = 16
    abstention_threshold: float = 0.36

    @classmethod
    def from_dict(
        cls,
        overrides: dict[str, Any] | None,
        base: "PipelineConfig | None" = None,
    ) -> "PipelineConfig":
        if base is not None:
            cfg = cls(**{f: getattr(base, f) for f in cls.__dataclass_fields__})
        else:
            cfg = cls()
        if not overrides:
            return cfg
        for field_name in cfg.__dataclass_fields__:
            if field_name in overrides and overrides[field_name] is not None:
                setattr(cfg, field_name, overrides[field_name])
        return cfg


def is_acl_scopes_authorized(item_scopes: list[str], acl_scopes: list[str] | None) -> bool:
    """Enforce strict ACL scope intersection (wildcard '*' is never permitted)."""
    if not item_scopes:
        return True
    user_scopes = {s.strip() for s in (acl_scopes or []) if s and s.strip() and s.strip() != "*"}
    if not user_scopes:
        return False
    if "public" in item_scopes:
        return True
    return bool(user_scopes.intersection(item_scopes))


def is_chunk_authorized(chunk: CompiledChunk, tenant_id: str, acl_scopes: list[str]) -> bool:
    """Enforce strict multi-tenant and ACL scope isolation (no wildcard '*' privilege escalation)."""
    if not tenant_id or chunk.tenant_id != tenant_id:
        return False
    return is_acl_scopes_authorized(chunk.acl_scopes, acl_scopes)


class HybridRetrievalPipeline:
    """Orchestrates BM25 + Vector + Graph retrieval, RRF fusion, reranking, and telemetry."""

    def __init__(
        self,
        bm25: BM25Retriever,
        vector_store: VectorStore,
        graph_store: GraphStore,
        reranker: CrossEncoderReranker | None = None,
        config: PipelineConfig | None = None,
        reference_time_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.bm25 = bm25
        self.vector_store = vector_store
        self.graph_store = graph_store
        self.graph_retriever = GraphRetriever(graph_store, max_hops=2)
        self.reranker = reranker or DeterministicCrossEncoder()
        self.config = config or PipelineConfig()
        self.reference_time_fn = reference_time_fn

    def retrieve(
        self,
        req: QueryRequest,
        chunks_by_id: dict[str, CompiledChunk],
        config: PipelineConfig | None = None,
        *,
        bm25_override: BM25Retriever | None = None,
    ) -> tuple[list[RetrievedChunk], LatencyBreakdown]:
        bm25 = bm25_override or self.bm25
        cfg = config or (
            PipelineConfig.from_dict(req.pipeline_config, base=self.config)
            if req.pipeline_config
            else self.config
        )
        latency = LatencyBreakdown()
        t_start = time.perf_counter()

        kb_filter = {k.strip() for k in (req.kb_ids or []) if k and k.strip()}
        ref_now = self.reference_time_fn() if self.reference_time_fn is not None else datetime.now(timezone.utc)

        def predicate(ch: CompiledChunk) -> bool:
            if not is_chunk_authorized(ch, req.tenant_id, req.acl_scopes):
                return False
            if kb_filter and (ch.kb_id or "default") not in kb_filter:
                return False
            if cfg.enable_version_governance and not req.include_deprecated:
                if ch.lifecycle_status in {"deprecated", "expired"}:
                    return False
                if is_expired_at(ch.expires_at, ref_now):
                    return False
            return True

        pool_k = max(cfg.candidate_pool_size, req.top_k * 3)
        merged: dict[str, RetrievedChunk] = {}

        # Stage 1: BM25
        bm25_hits: list[tuple[CompiledChunk, float]] = []
        if cfg.enable_bm25:
            t0 = time.perf_counter()
            bm25_hits = bm25.search(req.query, top_k=pool_k, predicate=predicate)
            latency.bm25_ms = (time.perf_counter() - t0) * 1000.0
            for ch, score in bm25_hits:
                rc = merged.setdefault(ch.chunk_id, RetrievedChunk(chunk=ch))
                rc.bm25_score = score
                if "bm25" not in rc.sources:
                    rc.sources.append("bm25")

        # Stage 2: Dense Vector
        vec_hits: list[tuple[CompiledChunk, float]] = []
        if cfg.enable_vector:
            t0 = time.perf_counter()
            vec_hits = self.vector_store.search(
                req.query,
                top_k=pool_k,
                predicate=predicate,
                tenant_id=req.tenant_id,
                acl_scopes=req.acl_scopes,
                include_deprecated=(not cfg.enable_version_governance or req.include_deprecated),
                kb_ids=sorted(kb_filter) if kb_filter else None,
                reference_time=ref_now,
            )
            latency.vector_ms = (time.perf_counter() - t0) * 1000.0
            for ch, score in vec_hits:
                rc = merged.setdefault(ch.chunk_id, RetrievedChunk(chunk=ch))
                rc.vector_score = score
                if "vector" not in rc.sources:
                    rc.sources.append("vector")

        # Stage 3: Graph 1-2 hop retrieval
        graph_hits: list[tuple[CompiledChunk, float, list[str]]] = []
        if cfg.enable_graph:
            t0 = time.perf_counter()
            graph_hits = self.graph_retriever.search(
                req.query,
                req.tenant_id,
                chunks_by_id,
                top_k=pool_k,
                include_deprecated=(not cfg.enable_version_governance or req.include_deprecated),
                predicate=predicate,
            )
            latency.graph_ms = (time.perf_counter() - t0) * 1000.0
            for ch, score, paths in graph_hits:
                rc = merged.setdefault(ch.chunk_id, RetrievedChunk(chunk=ch))
                rc.graph_score = score
                rc.graph_paths = list(paths)
                if "graph" not in rc.sources:
                    rc.sources.append("graph")

        # Stage 4: Reciprocal Rank Fusion (RRF)
        t0 = time.perf_counter()
        rrf_k = max(1, cfg.rrf_k)
        for rank, (ch, _) in enumerate(bm25_hits, start=1):
            merged[ch.chunk_id].rrf_score += cfg.bm25_weight / (rrf_k + rank)
        for rank, (ch, _) in enumerate(vec_hits, start=1):
            merged[ch.chunk_id].rrf_score += cfg.vector_weight / (rrf_k + rank)
        for rank, (ch, _, _) in enumerate(graph_hits, start=1):
            merged[ch.chunk_id].rrf_score += cfg.graph_weight / (rrf_k + rank)

        candidates = sorted(
            merged.values(),
            key=lambda rc: (-rc.rrf_score, -rc.vector_score, -rc.bm25_score, rc.chunk.chunk_id),
        )[:pool_k]
        latency.fusion_ms = (time.perf_counter() - t0) * 1000.0

        # Stage 5: Cross-Encoder Reranking
        if cfg.enable_reranker and candidates:
            t0 = time.perf_counter()
            query_entities = self.graph_store.resolve_entities(req.tenant_id, req.query)
            candidates = self.reranker.rerank(
                req.query,
                candidates,
                term_idf_fn=bm25.term_idf,
                query_entities=query_entities,
            )
            latency.rerank_ms = (time.perf_counter() - t0) * 1000.0
        else:
            # When reranker is disabled, expose normalized primary ranking score for transparency
            for cand in candidates:
                if cfg.enable_bm25 or cfg.enable_graph:
                    cand.rerank_score = min(1.0, cand.rrf_score * (rrf_k + 1) / max(1.0, cfg.bm25_weight + cfg.vector_weight + cfg.graph_weight))
                else:
                    cand.rerank_score = max(0.0, min(1.0, cand.vector_score))

        latency.total_ms = (time.perf_counter() - t_start) * 1000.0
        return candidates[: req.top_k], latency
