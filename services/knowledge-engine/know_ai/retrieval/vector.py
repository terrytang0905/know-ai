"""Dense vector retriever with pluggable Embedder and VectorStore interfaces."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
import hashlib
import math
import os
import re
from typing import Any, Callable

from know_ai.models import CompiledChunk, is_expired_at
from know_ai.text import tokenize

DEFAULT_EMBEDDING_MODEL = "intfloat/multilingual-e5-small"

# General-purpose bilingual enterprise concept clusters for deterministic offline dense embeddings.
# These represent broad domain semantics (not corpus-specific answers).
_CONCEPT_CLUSTERS: list[tuple[str, ...]] = [
    ("auth", "authentication", "oauth", "oauth2", "jwt", "sso", "token", "oidc", "credential", "认证", "登录", "鉴权", "令牌", "凭据"),
    ("retention", "archive", "purge", "ttl", "lifecycle", "delete", "expiry", "保留", "留存", "归档", "清理", "过期"),
    ("latency", "p50", "p95", "p99", "slo", "sla", "throughput", "qps", "availability", "uptime", "延迟", "时延", "吞吐", "可用性"),
    ("incident", "outage", "failover", "recovery", "rto", "rpo", "runbook", "oncall", "escalation", "sev1", "故障", "容灾", "恢复", "应急", "值班"),
    ("encryption", "kms", "hsm", "key", "rotation", "tls", "mtls", "cipher", "secret", "vault", "加密", "密钥", "轮换", "证书"),
    ("compliance", "audit", "gdpr", "pii", "soc2", "iso", "privacy", "governance", "policy", "合规", "审计", "隐私", "治理", "制度"),
    ("sync", "kafka", "reconcile", "reconciliation", "dlq", "idempotent", "offset", "event", "cdc", "同步", "对账", "幂等", "死信"),
    ("acl", "rbac", "abac", "permission", "tenant", "scope", "isolation", "access", "role", "权限", "租户", "隔离", "访问"),
    ("deploy", "canary", "rollback", "release", "cicd", "kubernetes", "helm", "drain", "发布", "灰度", "回滚", "上线"),
    ("billing", "quota", "cost", "budget", "rate", "limit", "throttle", "tier", "计费", "配额", "限流", "成本"),
    ("graph", "ontology", "dependency", "depends", "lineage", "relation", "upstream", "downstream", "图谱", "本体", "依赖", "血缘", "上下游"),
    ("search", "retrieval", "vector", "embedding", "bm25", "rerank", "hybrid", "rrf", "chunk", "检索", "向量", "重排", "切片"),
    ("database", "storage", "backup", "snapshot", "replica", "postgres", "redis", "milvus", "neo4j", "数据库", "存储", "备份", "副本"),
    ("monitoring", "metrics", "alert", "trace", "logging", "telemetry", "prometheus", "dashboard", "监控", "告警", "指标", "日志"),
    ("approval", "change", "review", "committee", "exception", "waiver", "signoff", "审批", "变更", "豁免", "评审"),
    ("onboarding", "offboarding", "access", "provision", "deprovision", "iam", "入职", "离职", "开通", "回收"),
]

_WORD_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")


class Embedder(ABC):
    """Pluggable embedding backend (Phase 1: deterministic offline; Wave 2B: SentenceTransformers E5)."""

    @property
    @abstractmethod
    def dimension(self) -> int:
        ...

    @abstractmethod
    def embed(self, text: str) -> list[float]:
        ...

    def embed_query(self, text: str) -> list[float]:
        return self.embed(text)

    def embed_passage(self, text: str) -> list[float]:
        return self.embed(text)

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_passage(t) for t in texts]

    def warmup(self) -> None:
        return None

    def backend_info(self) -> dict[str, Any]:
        return {
            "backend": "deterministic",
            "model": "deterministic-concept-hash-v1",
            "dimension": self.dimension,
            "status": "ok",
        }


class DeterministicDenseEmbedder(Embedder):
    """Offline reproducible dense embedder combining subword n-grams and bilingual concept projections."""

    def __init__(self, dim: int = 256) -> None:
        if dim < 64:
            raise ValueError("dim must be >= 64")
        self._dim = dim
        self._concept_dim = min(64, len(_CONCEPT_CLUSTERS) * 2)
        self._hash_dim = dim - self._concept_dim
        self._concept_lookup: dict[str, list[int]] = {}
        for idx, words in enumerate(_CONCEPT_CLUSTERS):
            for w in words:
                self._concept_lookup.setdefault(w, []).append(idx)

    @property
    def dimension(self) -> int:
        return self._dim

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        if not text:
            return vec

        tokens = tokenize(text, include_subtokens=True)
        # 1. Token + subword char-ngram hashed projections (captures morphological/semantic overlap)
        for tok in tokens:
            self._add_hashed(vec, f"t:{tok}", 1.0)
            # Subword 3-grams for English words >= 4 chars
            if len(tok) >= 4 and tok.isascii():
                for i in range(len(tok) - 2):
                    self._add_hashed(vec, f"g3:{tok[i:i+3]}", 0.35)

            # 2. Bilingual domain concept projections
            concept_ids = self._concept_lookup.get(tok)
            if concept_ids:
                for cid in concept_ids:
                    slot = self._hash_dim + (cid * 2) % self._concept_dim
                    vec[slot] += 1.6

        # Also check raw CJK substrings for concept hits
        raw_low = text.lower()
        for word, cids in self._concept_lookup.items():
            if any("\u4e00" <= ch <= "\u9fff" for ch in word) and word in raw_low:
                for cid in cids:
                    slot = self._hash_dim + (cid * 2 + 1) % self._concept_dim
                    vec[slot] += 1.4

        # L2 normalize
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 1e-12:
            inv = 1.0 / norm
            vec = [v * inv for v in vec]
        return vec

    def _add_hashed(self, vec: list[float], feature: str, weight: float) -> None:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        h1 = int.from_bytes(digest[:4], "little")
        h2 = int.from_bytes(digest[4:], "little")
        idx = h1 % self._hash_dim
        sign = 1.0 if (h2 & 1) == 0 else -1.0
        vec[idx] += sign * weight

    def backend_info(self) -> dict[str, Any]:
        return {
            "backend": "deterministic",
            "model": "deterministic-concept-hash-v1",
            "dimension": self._dim,
            "status": "ok",
        }


class SentenceTransformersEmbedder(Embedder):
    """Real multilingual semantic embedder backed by sentence-transformers (e.g. intfloat/multilingual-e5-small)."""

    def __init__(
        self,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        *,
        device: str | None = None,
        model: Any | None = None,
        dimension: int | None = None,
    ) -> None:
        self.model_name = (model_name or DEFAULT_EMBEDDING_MODEL).strip()
        if not self.model_name:
            raise ValueError("EMBEDDING_MODEL must not be empty")
        self.device = (device or os.environ.get("EMBEDDING_DEVICE", "cpu")).strip() or "cpu"
        self._model = model
        self._dimension = dimension
        self._is_e5 = "e5" in self.model_name.lower()

    def _load(self) -> Any:
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer  # type: ignore
            except ImportError as exc:
                raise RuntimeError(
                    "sentence-transformers is required for EMBEDDER_BACKEND=sentence-transformers. "
                    "Install with: uv pip install -e '.[rerank]'"
                ) from exc
            self._model = SentenceTransformer(self.model_name, device=self.device)
        if self._dimension is None:
            dim_fn = getattr(self._model, "get_embedding_dimension", None) or getattr(
                self._model, "get_sentence_embedding_dimension", None
            )
            if callable(dim_fn):
                dim_val = dim_fn()
                if dim_val is not None:
                    self._dimension = int(dim_val)
        return self._model

    def warmup(self) -> None:
        """Eagerly load the embedding model and resolve its output dimension."""
        self._load()

    @property
    def dimension(self) -> int:
        if self._dimension is not None:
            return self._dimension
        if self._model is not None:
            self._load()
            if self._dimension is not None:
                return self._dimension
        low = self.model_name.lower()
        if "e5-small" in low or "minilm" in low:
            return 384
        if "e5-base" in low:
            return 768
        if "e5-large" in low:
            return 1024
        self._load()
        if self._dimension is None:
            sample = self.embed("probe")
            self._dimension = len(sample)
        return self._dimension

    def _format_query(self, text: str) -> str:
        clean = (text or "").strip()
        if not clean:
            return ""
        if self._is_e5 and not clean.lower().startswith("query: "):
            return f"query: {clean}"
        return clean

    def _format_passage(self, text: str) -> str:
        clean = (text or "").strip()
        if not clean:
            return ""
        if self._is_e5 and not clean.lower().startswith("passage: "):
            return f"passage: {clean}"
        return clean

    def _encode_batch(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._load()
        raw = model.encode(texts, normalize_embeddings=True)
        out: list[list[float]] = []
        for row in raw:
            vec = [float(x) for x in row]
            # Guarantee unit L2 norm even for fake/mock models in unit tests
            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 1e-12 and abs(norm - 1.0) > 1e-4:
                inv = 1.0 / norm
                vec = [v * inv for v in vec]
            out.append(vec)
        if out and self._dimension is None:
            self._dimension = len(out[0])
        return out

    def embed(self, text: str) -> list[float]:
        return self.embed_passage(text)

    def embed_query(self, text: str) -> list[float]:
        formatted = self._format_query(text)
        if not formatted:
            return [0.0] * self.dimension
        return self._encode_batch([formatted])[0]

    def embed_passage(self, text: str) -> list[float]:
        formatted = self._format_passage(text)
        if not formatted:
            return [0.0] * self.dimension
        return self._encode_batch([formatted])[0]

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        formatted = [self._format_passage(t) for t in texts]
        non_empty_indices = [idx for idx, s in enumerate(formatted) if s]
        vectors: list[list[float]] = [[0.0] * self.dimension for _ in texts]
        if non_empty_indices:
            batch_vecs = self._encode_batch([formatted[idx] for idx in non_empty_indices])
            for idx, vec in zip(non_empty_indices, batch_vecs):
                vectors[idx] = vec
        return vectors

    def backend_info(self) -> dict[str, Any]:
        return {
            "backend": "sentence-transformers",
            "model": self.model_name,
            "dimension": self.dimension,
            "device": self.device,
            "e5_prefixed": self._is_e5,
            "loaded": self._model is not None,
            "status": "ok",
        }


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    return sum(x * y for x, y in zip(a, b))


class VectorStore(ABC):
    """Abstract Vector Store interface (Phase 1: InMemoryVectorStore; Phase 2: MilvusVectorStore)."""

    @abstractmethod
    def upsert_chunks(self, chunks: list[CompiledChunk]) -> None:
        ...

    @abstractmethod
    def delete_document(self, doc_id: str, tenant_id: str | None = None) -> None:
        ...

    def delete_doc(self, tenant_id: str, doc_id: str) -> None:
        self.delete_document(doc_id, tenant_id=tenant_id)

    @abstractmethod
    def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        predicate: Callable[[CompiledChunk], bool] | None = None,
        tenant_id: str | None = None,
        acl_scopes: list[str] | None = None,
        include_deprecated: bool = False,
        kb_ids: list[str] | None = None,
        reference_time: datetime | None = None,
    ) -> list[tuple[CompiledChunk, float]]:
        ...

    def list_all_chunks(self) -> list[CompiledChunk]:
        """Return all persisted chunks for cold-restart hydration."""
        return []

    def backend_info(self) -> dict[str, Any]:
        return {"backend": "memory", "status": "ok"}

    def close(self) -> None:
        return None


class InMemoryVectorStore(VectorStore):
    """In-memory dense vector store with exact cosine similarity search."""

    def __init__(self, embedder: Embedder | None = None) -> None:
        self.embedder = embedder or DeterministicDenseEmbedder()
        self._chunks: dict[str, CompiledChunk] = {}
        self._vectors: dict[str, list[float]] = {}

    def upsert_chunks(self, chunks: list[CompiledChunk]) -> None:
        if not chunks:
            return
        doc_keys = {(ch.tenant_id, ch.doc_id) for ch in chunks}
        for tenant_id, doc_id in doc_keys:
            self.delete_document(doc_id, tenant_id=tenant_id)
        contents = [f"{ch.section_path}\n{ch.text}" for ch in chunks]
        vectors = self.embedder.embed_passages(contents)
        for ch, vec in zip(chunks, vectors):
            self._chunks[ch.chunk_id] = ch
            self._vectors[ch.chunk_id] = vec

    def delete_document(self, doc_id: str, tenant_id: str | None = None) -> None:
        to_remove = [
            cid
            for cid, ch in self._chunks.items()
            if ch.doc_id == doc_id and (tenant_id is None or ch.tenant_id == tenant_id)
        ]
        for cid in to_remove:
            self._chunks.pop(cid, None)
            self._vectors.pop(cid, None)

    def list_all_chunks(self) -> list[CompiledChunk]:
        return [self._chunks[cid] for cid in sorted(self._chunks.keys())]

    def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        predicate: Callable[[CompiledChunk], bool] | None = None,
        tenant_id: str | None = None,
        acl_scopes: list[str] | None = None,
        include_deprecated: bool = False,
        kb_ids: list[str] | None = None,
        reference_time: datetime | None = None,
    ) -> list[tuple[CompiledChunk, float]]:
        if not query or not self._chunks:
            return []
        kb_filter = {k.strip() for k in (kb_ids or []) if k and k.strip()}
        ref_now = reference_time or datetime.now(timezone.utc)
        q_vec = self.embedder.embed_query(query)
        scored: list[tuple[CompiledChunk, float]] = []
        for cid, ch in self._chunks.items():
            if tenant_id is not None and ch.tenant_id != tenant_id:
                continue
            if kb_filter and (ch.kb_id or "default") not in kb_filter:
                continue
            if acl_scopes is not None and ch.acl_scopes:
                user_scopes = {s.strip() for s in acl_scopes if s and s.strip() and s.strip() != "*"}
                if not user_scopes:
                    continue
                if "public" not in ch.acl_scopes and not user_scopes.intersection(ch.acl_scopes):
                    continue
            if not include_deprecated:
                if predicate is None and ch.lifecycle_status in {"deprecated", "expired"}:
                    continue
                if is_expired_at(ch.expires_at, ref_now):
                    continue
            if predicate is not None and not predicate(ch):
                continue
            sim = cosine_similarity(q_vec, self._vectors[cid])
            if sim > 0.0:
                scored.append((ch, sim))
        scored.sort(key=lambda item: (-item[1], item[0].chunk_id))
        return scored[:top_k]

    def backend_info(self) -> dict[str, Any]:
        return {
            "backend": "memory",
            "status": "ok",
            "dimension": self.embedder.dimension,
            "chunks": len(self._chunks),
        }
