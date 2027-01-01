"""Core data models shared across compiler, retrieval, generation, and HTTP API."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import re
from typing import Any


DEFAULT_KB_ID = "default"
_KB_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")

VALID_LIFECYCLE_STATUSES = {"active", "deprecated", "conflicted", "expired"}
VALID_RELATION_TYPES = {
    "SUPERSEDES",
    "DEPENDS_ON",
    "BELONGS_TO",
    "REQUIRES",
    "CONFLICTS_WITH",
}


def normalize_kb_id(kb_id: str | None) -> str:
    """Validate and normalize a Knowledge Base space identifier (defaults to 'default')."""
    raw = (kb_id or "").strip()
    if not raw:
        return DEFAULT_KB_ID
    if not _KB_ID_RE.match(raw):
        raise ValueError(
            f"Invalid kb_id {raw!r}: must start with alphanumeric and contain only [a-zA-Z0-9._-] (max 64 chars)"
        )
    return raw


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_dt(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime (or None if empty/invalid)."""
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def is_expired_at(expires_at: str | None, now: datetime) -> bool:
    """Return True when expires_at is a valid timestamp at or before now."""
    exp = parse_iso_dt(expires_at)
    if exp is None:
        return False
    ref = now.astimezone(timezone.utc) if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    return exp <= ref


@dataclass
class KnowledgeBase:
    """Tenant-scoped Knowledge Base space metadata."""

    kb_id: str
    tenant_id: str
    name: str
    description: str = ""
    default_acl_scopes: list[str] = field(default_factory=lambda: ["public"])
    source_tags: list[str] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    status: str = "active"

    def __post_init__(self) -> None:
        self.kb_id = normalize_kb_id(self.kb_id)
        self.tenant_id = self.tenant_id.strip()
        self.name = (self.name or self.kb_id).strip()
        self.description = (self.description or "").strip()
        scopes = sorted({str(s).strip() for s in (self.default_acl_scopes or []) if str(s).strip() and str(s).strip() != "*"})
        self.default_acl_scopes = scopes or ["public"]
        self.source_tags = sorted({str(t).strip() for t in (self.source_tags or []) if str(t).strip()})
        now = _utc_now_iso()
        if not self.created_at:
            self.created_at = now
        if not self.updated_at:
            self.updated_at = self.created_at
        self.status = (self.status or "active").strip() or "active"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "KnowledgeBase":
        return cls(
            kb_id=str(data.get("kb_id", "")),
            tenant_id=str(data.get("tenant_id", "")),
            name=str(data.get("name", "")),
            description=str(data.get("description", "")),
            default_acl_scopes=list(data.get("default_acl_scopes") or ["public"]),
            source_tags=list(data.get("source_tags") or []),
            created_at=str(data.get("created_at", "")),
            updated_at=str(data.get("updated_at", "")),
            status=str(data.get("status", "active")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "kb_id": self.kb_id,
            "tenant_id": self.tenant_id,
            "name": self.name,
            "description": self.description,
            "default_acl_scopes": list(self.default_acl_scopes),
            "source_tags": list(self.source_tags),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "status": self.status,
        }


def _meta_str(meta: dict[str, Any] | None, key: str) -> str:
    if not meta:
        return ""
    val = meta.get(key)
    if isinstance(val, str):
        return val.strip()
    return ""


def compute_envelope_hash(
    *,
    raw_content: str,
    version: str = "",
    acl_scopes: list[str] | None = None,
    kb_id: str = DEFAULT_KB_ID,
    doc_family: str = "",
    doc_id: str = "",
    source: str = "",
    source_format: str = "",
    effective_at: str = "",
    expires_at: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> str:
    """Compute canonical SHA-256 fingerprint across content & compilation/governance metadata (mirrors Go ComputeEnvelopeHash)."""
    meta = metadata or {}
    norm_kb = (kb_id or DEFAULT_KB_ID).strip() or DEFAULT_KB_ID
    norm_family = (doc_family or doc_id or "").strip()
    norm_source = (source or "").strip()
    norm_fmt = (source_format or _meta_str(meta, "source_format")).strip().lower()
    norm_eff = (effective_at or "").strip()
    norm_exp = (expires_at or "").strip()
    title = _meta_str(meta, "title")
    policy_topic = _meta_str(meta, "policy_topic")
    policy_value = _meta_str(meta, "policy_value")
    sorted_scopes = sorted({str(s).strip() for s in (acl_scopes or []) if str(s).strip()})

    h = hashlib.sha256()
    h.update(raw_content.encode("utf-8"))
    h.update(b"\x00v:")
    h.update((version or "").strip().encode("utf-8"))
    h.update(b"\x00acl:")
    h.update(",".join(sorted_scopes).encode("utf-8"))
    h.update(b"\x00kb:")
    h.update(norm_kb.encode("utf-8"))
    h.update(b"\x00fam:")
    h.update(norm_family.encode("utf-8"))
    h.update(b"\x00src:")
    h.update(norm_source.encode("utf-8"))
    h.update(b"\x00fmt:")
    h.update(norm_fmt.encode("utf-8"))
    h.update(b"\x00eff:")
    h.update(norm_eff.encode("utf-8"))
    h.update(b"\x00exp:")
    h.update(norm_exp.encode("utf-8"))
    h.update(b"\x00title:")
    h.update(title.encode("utf-8"))
    h.update(b"\x00ptopic:")
    h.update(policy_topic.encode("utf-8"))
    h.update(b"\x00pval:")
    h.update(policy_value.encode("utf-8"))
    return h.hexdigest()


def compute_content_hash(raw_content: str, version: str = "", acl_scopes: list[str] | None = None) -> str:
    """Compute a deterministic SHA-256 content hash for legacy callers."""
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
    kb_id: str = DEFAULT_KB_ID
    source_format: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.doc_id = self.doc_id.strip()
        self.doc_family = (self.doc_family or self.doc_id).strip()
        self.source = (self.source or "manual").strip()
        self.tenant_id = self.tenant_id.strip()
        self.version = (self.version or "v1.0").strip()
        self.kb_id = normalize_kb_id(self.kb_id)
        self.effective_at = (self.effective_at or "").strip()
        if self.expires_at is not None:
            trimmed_exp = str(self.expires_at).strip()
            self.expires_at = trimmed_exp or None
        self.source_format = (self.source_format or str((self.metadata or {}).get("source_format") or "")).strip().lower()
        self.acl_scopes = sorted({s.strip() for s in (self.acl_scopes or []) if s and s.strip()})
        if not self.content_hash:
            self.content_hash = compute_envelope_hash(
                raw_content=self.raw_content,
                version=self.version,
                acl_scopes=self.acl_scopes,
                kb_id=self.kb_id,
                doc_family=self.doc_family,
                doc_id=self.doc_id,
                source=self.source,
                source_format=self.source_format,
                effective_at=self.effective_at,
                expires_at=self.expires_at,
                metadata=self.metadata,
            )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DocumentEnvelope":
        meta = dict(data.get("metadata") or {})
        raw_kb = data.get("kb_id")
        if not raw_kb and meta.get("kb_id"):
            raw_kb = meta.get("kb_id")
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
            kb_id=str(raw_kb or DEFAULT_KB_ID),
            source_format=str(data.get("source_format") or meta.get("source_format") or ""),
            metadata=meta,
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "doc_id": self.doc_id,
            "doc_family": self.doc_family,
            "source": self.source,
            "tenant_id": self.tenant_id,
            "kb_id": self.kb_id,
            "acl_scopes": list(self.acl_scopes),
            "version": self.version,
            "effective_at": self.effective_at,
            "expires_at": self.expires_at,
            "content_hash": self.content_hash,
            "raw_content": self.raw_content,
            "metadata": dict(self.metadata),
        }
        if self.source_format:
            payload["source_format"] = self.source_format
        return payload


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
    kb_id: str = DEFAULT_KB_ID
    expires_at: str | None = None
    entities: list[str] = field(default_factory=list)
    lifecycle_status: str = "active"
    conflict_doc_ids: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.kb_id = (self.kb_id or DEFAULT_KB_ID).strip() or DEFAULT_KB_ID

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
            "kb_id": self.kb_id,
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
            "kb_id": self.chunk.kb_id,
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
    kb_ids: list[str] = field(default_factory=list)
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

        raw_kb_ids: list[str] = []
        if isinstance(data.get("kb_ids"), list):
            for item in data["kb_ids"]:
                val = str(item).strip()
                if val:
                    raw_kb_ids.append(normalize_kb_id(val))
        singular_kb = str(data.get("kb_id") or "").strip()
        if singular_kb:
            raw_kb_ids.append(normalize_kb_id(singular_kb))
        kb_ids = list(dict.fromkeys(raw_kb_ids))

        return cls(
            query=str(data.get("query", "")).strip(),
            tenant_id=str(data.get("tenant_id", "")).strip(),
            acl_scopes=sorted({str(s).strip() for s in (data.get("acl_scopes") or []) if str(s).strip()}),
            top_k=max(1, min(int(data.get("top_k", 5)), 50)),
            include_deprecated=bool(data.get("include_deprecated", False)),
            kb_ids=kb_ids,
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
