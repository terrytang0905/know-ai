"""Core data models shared across compiler, retrieval, generation, and HTTP API."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from typing import Any


VALID_LIFECYCLE_STATUSES = {"active", "deprecated", "conflicted", "expired"}
VALID_RELATION_TYPES = {
    "SUPERSEDES",
    "DEPENDS_ON",
    "BELONGS_TO",
    "REQUIRES",
    "CONFLICTS_WITH",
}


def compute_content_hash(raw_content: str, version: str = "", acl_scopes: list[str] | None = None) -> str:
    """Compute a deterministic SHA-256 content hash for idempotency checks."""
    h = hashlib.sha256()
    h.update(raw_content.encode("utf-8"))
    if version:
        h.update(b"\x00v:")
        h.update(version.encode("utf-8"))
    if acl_scopes is not None:
        h.update(b"\x00acl:")
        h.update(",".join(sorted(acl_scopes)).encode("utf-8"))
    return h.hexdigest()


@dataclass
class DocumentEnvelope:
    """Canonical ingestion envelope aligned with services/gateway-sync."""

    doc_id: str
    doc_family: str
    source: str
    tenant_id: str
    acl_scopes: list[str]
    version: str
    effective_at: str
    raw_content: str
    content_hash: str = ""
    expires_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.doc_id = self.doc_id.strip()
        self.doc_family = (self.doc_family or self.doc_id).strip()
        self.source = (self.source or "manual").strip()
        self.tenant_id = self.tenant_id.strip()
        self.version = (self.version or "v1.0").strip()
        self.acl_scopes = sorted({s.strip() for s in (self.acl_scopes or []) if s and s.strip()})
        if not self.content_hash:
            self.content_hash = compute_content_hash(self.raw_content, self.version, self.acl_scopes)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DocumentEnvelope":
        return cls(
            doc_id=str(data.get("doc_id", "")),
            doc_family=str(data.get("doc_family", "")),
            source=str(data.get("source", "manual")),
            tenant_id=str(data.get("tenant_id", "")),
            acl_scopes=list(data.get("acl_scopes") or []),
            version=str(data.get("version", "v1.0")),
            effective_at=str(data.get("effective_at", "")),
            expires_at=data.get("expires_at") or None,
            content_hash=str(data.get("content_hash", "")),
            raw_content=str(data.get("raw_content", "")),
            metadata=dict(data.get("metadata") or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "doc_family": self.doc_family,
            "source": self.source,
            "tenant_id": self.tenant_id,
            "acl_scopes": list(self.acl_scopes),
            "version": self.version,
            "effective_at": self.effective_at,
            "expires_at": self.expires_at,
            "content_hash": self.content_hash,
            "raw_content": self.raw_content,
            "metadata": dict(self.metadata),
        }


@dataclass
class CompiledChunk:
    """Structure-preserving compiled unit ready for hybrid indexing."""

    chunk_id: str
    doc_id: str
    doc_family: str
    tenant_id: str
    acl_scopes: list[str]
    version: str
    effective_at: str
    content_hash: str
    section_path: str
    chunk_type: str  # "text" | "table"
    text: str
    source: str = ""
    expires_at: str | None = None
    entities: list[str] = field(default_factory=list)
    lifecycle_status: str = "active"
    conflict_doc_ids: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def citation_tag(self) -> str:
        section = self.section_path or "Document"
        return f"[{self.doc_id}@{self.version} §{section}]"

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "doc_family": self.doc_family,
            "tenant_id": self.tenant_id,
            "acl_scopes": list(self.acl_scopes),
            "version": self.version,
            "effective_at": self.effective_at,
            "expires_at": self.expires_at,
            "content_hash": self.content_hash,
            "section_path": self.section_path,
            "chunk_type": self.chunk_type,
            "text": self.text,
            "source": self.source,
            "entities": list(self.entities),
            "lifecycle_status": self.lifecycle_status,
            "conflict_doc_ids": list(self.conflict_doc_ids),
            "metadata": dict(self.metadata),
        }


@dataclass
class EntityNode:
    entity_id: str
    name: str
    entity_type: str
    aliases: list[str] = field(default_factory=list)
    tenant_id: str = "default"


@dataclass
class RelationEdge:
    source_id: str
    relation: str
    target_id: str
    doc_id: str
    tenant_id: str = "default"
    weight: float = 1.0


@dataclass
class RetrievedChunk:
    chunk: CompiledChunk
    bm25_score: float = 0.0
    vector_score: float = 0.0
    graph_score: float = 0.0
    rrf_score: float = 0.0
    rerank_score: float = 0.0
    sources: list[str] = field(default_factory=list)
    graph_paths: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk.chunk_id,
            "doc_id": self.chunk.doc_id,
            "doc_family": self.chunk.doc_family,
            "version": self.chunk.version,
            "section_path": self.chunk.section_path,
            "chunk_type": self.chunk.chunk_type,
            "lifecycle_status": self.chunk.lifecycle_status,
            "conflict_doc_ids": list(self.chunk.conflict_doc_ids),
            "bm25_score": round(self.bm25_score, 6),
            "vector_score": round(self.vector_score, 6),
            "graph_score": round(self.graph_score, 6),
            "rrf_score": round(self.rrf_score, 6),
            "rerank_score": round(self.rerank_score, 6),
            "sources": list(self.sources),
            "graph_paths": list(self.graph_paths),
            "citation_tag": self.chunk.citation_tag,
            "excerpt": self.chunk.text[:240],
        }


@dataclass
class Citation:
    tag: str
    doc_id: str
    version: str
    section_path: str
    chunk_id: str
    score: float
    lifecycle_status: str
    excerpt: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "tag": self.tag,
            "doc_id": self.doc_id,
            "version": self.version,
            "section_path": self.section_path,
            "chunk_id": self.chunk_id,
            "score": round(self.score, 6),
            "lifecycle_status": self.lifecycle_status,
            "excerpt": self.excerpt,
        }


@dataclass
class LatencyBreakdown:
    bm25_ms: float = 0.0
    vector_ms: float = 0.0
    graph_ms: float = 0.0
    fusion_ms: float = 0.0
    rerank_ms: float = 0.0
    generation_ms: float = 0.0
    total_ms: float = 0.0

    def to_dict(self) -> dict[str, float]:
        return {
            "bm25_ms": round(self.bm25_ms, 3),
            "vector_ms": round(self.vector_ms, 3),
            "graph_ms": round(self.graph_ms, 3),
            "fusion_ms": round(self.fusion_ms, 3),
            "rerank_ms": round(self.rerank_ms, 3),
            "generation_ms": round(self.generation_ms, 3),
            "total_ms": round(self.total_ms, 3),
        }


@dataclass
class QueryRequest:
    query: str
    tenant_id: str
    acl_scopes: list[str]
    top_k: int = 5
    include_deprecated: bool = False
    pipeline_config: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "QueryRequest":
        cfg = dict(data.get("pipeline_config") or {})
        if "enable_bm25" in data and data["enable_bm25"] is not None:
            cfg["enable_bm25"] = bool(data["enable_bm25"])
        if "enable_vector" in data and data["enable_vector"] is not None:
            cfg["enable_vector"] = bool(data["enable_vector"])
        if "enable_graph" in data and data["enable_graph"] is not None:
            cfg["enable_graph"] = bool(data["enable_graph"])
        if "enable_rerank" in data and data["enable_rerank"] is not None:
            cfg["enable_reranker"] = bool(data["enable_rerank"])
        if "enable_reranker" in data and data["enable_reranker"] is not None:
            cfg["enable_reranker"] = bool(data["enable_reranker"])
        return cls(
            query=str(data.get("query", "")).strip(),
            tenant_id=str(data.get("tenant_id", "")).strip(),
            acl_scopes=sorted({str(s).strip() for s in (data.get("acl_scopes") or []) if str(s).strip()}),
            top_k=max(1, min(int(data.get("top_k", 5)), 50)),
            include_deprecated=bool(data.get("include_deprecated", False)),
            pipeline_config=cfg,
        )


@dataclass
class QueryResponse:
    query: str
    answer: str
    abstained: bool
    abstention_reason: str | None
    confidence: float
    citations: list[Citation]
    conflict_warnings: list[str]
    retrieved_chunks: list[dict[str, Any]]
    latency_ms: LatencyBreakdown
    generation_mode: str = "extractive"
    generator_model: str = "deterministic-extractive-v1"
    fallback_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "query": self.query,
            "answer": self.answer,
            "abstained": self.abstained,
            "abstention_reason": self.abstention_reason,
            "confidence": round(self.confidence, 6),
            "citations": [c.to_dict() for c in self.citations],
            "conflict_warnings": list(self.conflict_warnings),
            "retrieved_chunks": list(self.retrieved_chunks),
            "latency_ms": self.latency_ms.to_dict(),
            "generation_mode": self.generation_mode,
            "generator_model": self.generator_model,
        }
        if self.fallback_reason is not None:
            payload["fallback_reason"] = self.fallback_reason
        return payload
