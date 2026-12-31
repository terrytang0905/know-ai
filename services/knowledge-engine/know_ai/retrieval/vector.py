"""Dense vector retriever with pluggable Embedder and VectorStore interfaces."""

from __future__ import annotations

from abc import ABC, abstractmethod
import hashlib
import math
import re
from typing import Any, Callable

from know_ai.models import CompiledChunk
from know_ai.text import tokenize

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
    """Pluggable embedding backend (Phase 1: deterministic offline; Phase 2: local/hosted model)."""

    @property
    @abstractmethod
    def dimension(self) -> int:
        ...

    @abstractmethod
    def embed(self, text: str) -> list[float]:
        ...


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
    ) -> list[tuple[CompiledChunk, float]]:
        ...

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
        doc_keys = {(ch.tenant_id, ch.doc_id) for ch in chunks}
        for tenant_id, doc_id in doc_keys:
            self.delete_document(doc_id, tenant_id=tenant_id)
        for ch in chunks:
            self._chunks[ch.chunk_id] = ch
            # Embed prose + section context
            content = f"{ch.section_path}\n{ch.text}"
            self._vectors[ch.chunk_id] = self.embedder.embed(content)

    def delete_document(self, doc_id: str, tenant_id: str | None = None) -> None:
        to_remove = [
            cid
            for cid, ch in self._chunks.items()
            if ch.doc_id == doc_id and (tenant_id is None or ch.tenant_id == tenant_id)
        ]
        for cid in to_remove:
            self._chunks.pop(cid, None)
            self._vectors.pop(cid, None)

    def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        predicate: Callable[[CompiledChunk], bool] | None = None,
        tenant_id: str | None = None,
        acl_scopes: list[str] | None = None,
        include_deprecated: bool = False,
    ) -> list[tuple[CompiledChunk, float]]:
        if not query or not self._chunks:
            return []
        q_vec = self.embedder.embed(query)
        scored: list[tuple[CompiledChunk, float]] = []
        for cid, ch in self._chunks.items():
            if tenant_id is not None and ch.tenant_id != tenant_id:
                continue
            if acl_scopes is not None and ch.acl_scopes:
                user_scopes = set(acl_scopes)
                if "*" not in user_scopes and "public" not in ch.acl_scopes and not user_scopes.intersection(ch.acl_scopes):
                    continue
            if not include_deprecated and predicate is None and ch.lifecycle_status in {"deprecated", "expired"}:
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
