"""Dedicated vector stores for Layered Agent Memories (strictly isolated from KB chunks)."""

from __future__ import annotations

from abc import ABC, abstractmethod
import json
import os
import sys
import time
from typing import Any

from know_ai.memory.models import MemoryItem
from know_ai.retrieval.milvus_store import (
    _FallbackDataType,
    _escape_milvus_str,
    _resolve_retry_config,
    _truncate_utf8,
)
from know_ai.retrieval.vector import DeterministicDenseEmbedder, Embedder, cosine_similarity

_MAX_CONTENT_BYTES = 60000
_MAX_META_BYTES = 60000


def build_memory_milvus_filter(
    *,
    tenant_id: str | None = None,
    user_id: str | None = None,
    agent_id: str | None = None,
    memory_types: list[str] | None = None,
    include_inactive: bool = False,
    memory_id: str | None = None,
) -> str:
    """Build a strict Milvus filter expression enforcing (tenant_id, user_id) isolation."""
    clauses: list[str] = []
    if tenant_id is not None:
        clauses.append(f'tenant_id == "{_escape_milvus_str(tenant_id)}"')
    if user_id is not None:
        clauses.append(f'user_id == "{_escape_milvus_str(user_id)}"')
    if agent_id:
        clauses.append(f'agent_id == "{_escape_milvus_str(agent_id)}"')
    if memory_id:
        clauses.append(f'memory_id == "{_escape_milvus_str(memory_id)}"')
    if not include_inactive:
        clauses.append('status == "active"')
    if memory_types:
        cleaned = sorted({m.strip().lower() for m in memory_types if m and m.strip()})
        if cleaned:
            arr = ", ".join(f'"{_escape_milvus_str(m)}"' for m in cleaned)
            clauses.append(f"memory_type in [{arr}]")
    return " and ".join(clauses)


def _memory_embedding_text(item: MemoryItem) -> str:
    parts = [item.memory_type]
    if item.memory_key:
        parts.append(item.memory_key)
    parts.append(item.content)
    return "\n".join(parts)


class MemoryVectorStore(ABC):
    """Abstract dedicated vector store for agent memories."""

    @abstractmethod
    def upsert_memory(self, item: MemoryItem) -> None:
        ...

    @abstractmethod
    def delete_memory(self, tenant_id: str, user_id: str, memory_id: str) -> None:
        ...

    @abstractmethod
    def search(
        self,
        query: str,
        *,
        tenant_id: str,
        user_id: str,
        top_k: int = 20,
        agent_id: str | None = None,
        session_id: str | None = None,
        memory_types: list[str] | None = None,
        include_inactive: bool = False,
    ) -> list[tuple[MemoryItem, float]]:
        ...

    def list_all_memories(self) -> list[MemoryItem]:
        return []

    def count_memories(self, tenant_id: str | None = None, user_id: str | None = None) -> int:
        return 0

    def backend_info(self) -> dict[str, Any]:
        return {"backend": "memory", "status": "ok"}

    def close(self) -> None:
        return None


class InMemoryMemoryVectorStore(MemoryVectorStore):
    """In-memory dedicated vector store for agent memories (isolated from KB chunks)."""

    def __init__(self, embedder: Embedder | None = None) -> None:
        self.embedder = embedder or DeterministicDenseEmbedder()
        self._items: dict[str, MemoryItem] = {}
        self._vectors: dict[str, list[float]] = {}

    def upsert_memory(self, item: MemoryItem) -> None:
        vec = self.embedder.embed_passage(_memory_embedding_text(item))
        self._items[item.memory_id] = MemoryItem.from_dict(item.to_dict())
        self._vectors[item.memory_id] = vec

    def delete_memory(self, tenant_id: str, user_id: str, memory_id: str) -> None:
        existing = self._items.get(memory_id)
        if existing is not None and existing.tenant_id == tenant_id and existing.user_id == user_id:
            self._items.pop(memory_id, None)
            self._vectors.pop(memory_id, None)

    def search(
        self,
        query: str,
        *,
        tenant_id: str,
        user_id: str,
        top_k: int = 20,
        agent_id: str | None = None,
        session_id: str | None = None,
        memory_types: list[str] | None = None,
        include_inactive: bool = False,
    ) -> list[tuple[MemoryItem, float]]:
        if not query or not self._items:
            return []
        type_set = {m.strip().lower() for m in (memory_types or []) if m and m.strip()}
        q_vec = self.embedder.embed_query(query)
        scored: list[tuple[MemoryItem, float]] = []
        for mid, item in self._items.items():
            if item.tenant_id != tenant_id or item.user_id != user_id:
                continue
            if agent_id and item.agent_id != agent_id:
                continue
            if session_id and item.session_id != session_id:
                continue
            if type_set and item.memory_type not in type_set:
                continue
            if not include_inactive and item.status != "active":
                continue
            sim = cosine_similarity(q_vec, self._vectors[mid])
            if sim > 0.0:
                scored.append((item, sim))
        scored.sort(key=lambda pair: (-pair[1], pair[0].memory_id))
        return scored[:top_k]

    def list_all_memories(self) -> list[MemoryItem]:
        return [MemoryItem.from_dict(self._items[mid].to_dict()) for mid in sorted(self._items.keys())]

    def count_memories(self, tenant_id: str | None = None, user_id: str | None = None) -> int:
        return sum(
            1
            for item in self._items.values()
            if (tenant_id is None or item.tenant_id == tenant_id)
            and (user_id is None or item.user_id == user_id)
        )

    def backend_info(self) -> dict[str, Any]:
        return {
            "backend": "memory",
            "collection": "in_memory_memories",
            "dimension": self.embedder.dimension,
            "memories": len(self._items),
            "status": "ok",
        }


class MilvusMemoryVectorStore(MemoryVectorStore):
    """Dedicated Milvus collection store for layered memories (never mixes with knowai_chunks)."""

    OUTPUT_FIELDS = [
        "memory_id",
        "tenant_id",
        "user_id",
        "agent_id",
        "memory_type",
        "status",
        "content",
        "metadata",
    ]

    def __init__(
        self,
        uri: str = "http://127.0.0.1:19530",
        collection_name: str = "knowai_memories",
        *,
        embedder: Embedder | None = None,
        token: str | None = None,
        metric_type: str = "COSINE",
        index_type: str = "FLAT",
        client: Any | None = None,
        connect_retries: int | None = None,
        connect_backoff_sec: float | None = None,
    ) -> None:
        self.uri = uri.strip()
        self.collection_name = collection_name.strip()
        if not self.uri:
            raise ValueError("MILVUS_URI must not be empty")
        if not self.collection_name:
            raise ValueError("MILVUS_MEMORY_COLLECTION must not be empty")
        self.embedder = embedder or DeterministicDenseEmbedder()
        self.token = token if token is not None else os.environ.get("MILVUS_TOKEN", "")
        self.metric_type = metric_type.upper()
        self.index_type = index_type.upper()

        retries, backoff_sec = _resolve_retry_config(connect_retries, connect_backoff_sec)
        milvus_client_cls: Any = None
        if client is None:
            try:
                from pymilvus import MilvusClient

                milvus_client_cls = MilvusClient
            except ImportError as exc:
                raise RuntimeError(
                    "pymilvus is required for MilvusMemoryVectorStore. "
                    "Install with: uv pip install -e '.[infra]'"
                ) from exc

        last_exc: Exception | None = None
        for attempt in range(1, retries + 1):
            created_locally = False
            try:
                if client is not None:
                    self._client = client
                else:
                    kwargs: dict[str, Any] = {"uri": self.uri}
                    if self.token:
                        kwargs["token"] = self.token
                    self._client = milvus_client_cls(**kwargs)
                    created_locally = True
                self._ensure_collection()
                return
            except ValueError:
                raise
            except Exception as exc:
                last_exc = exc
                if created_locally:
                    close_fn = getattr(self._client, "close", None)
                    if callable(close_fn):
                        try:
                            close_fn()
                        except Exception:
                            pass
                if attempt >= retries:
                    raise
                delay = min(backoff_sec * attempt, 10.0)
                print(
                    f"[know_ai] Milvus memory collection bootstrap attempt {attempt}/{retries} failed ({exc}); "
                    f"retrying in {delay:.1f}s...",
                    file=sys.stderr,
                    flush=True,
                )
                if delay > 0:
                    time.sleep(delay)
        if last_exc is not None:  # pragma: no cover
            raise last_exc

    def _ensure_collection(self) -> None:
        if self._client.has_collection(self.collection_name):
            self._verify_existing_collection_dimension()
            self._client.load_collection(self.collection_name)
            return

        try:
            from pymilvus import DataType
        except ImportError:
            DataType = _FallbackDataType  # type: ignore[assignment]

        schema = self._client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field(field_name="memory_id", datatype=DataType.VARCHAR, is_primary=True, max_length=256)
        schema.add_field(field_name="vector", datatype=DataType.FLOAT_VECTOR, dim=self.embedder.dimension)
        schema.add_field(field_name="tenant_id", datatype=DataType.VARCHAR, max_length=128)
        schema.add_field(field_name="user_id", datatype=DataType.VARCHAR, max_length=128)
        schema.add_field(field_name="agent_id", datatype=DataType.VARCHAR, max_length=128)
        schema.add_field(field_name="memory_type", datatype=DataType.VARCHAR, max_length=32)
        schema.add_field(field_name="status", datatype=DataType.VARCHAR, max_length=32)
        schema.add_field(field_name="content", datatype=DataType.VARCHAR, max_length=65535)
        schema.add_field(field_name="metadata", datatype=DataType.VARCHAR, max_length=65535)

        index_params = self._client.prepare_index_params()
        index_params.add_index(
            field_name="vector",
            index_type=self.index_type,
            metric_type=self.metric_type,
        )

        self._client.create_collection(
            collection_name=self.collection_name,
            schema=schema,
            index_params=index_params,
            consistency_level="Strong",
        )
        self._client.load_collection(self.collection_name)

    def _verify_existing_collection_dimension(self) -> None:
        describe_fn = getattr(self._client, "describe_collection", None)
        if not callable(describe_fn):
            return
        try:
            desc = describe_fn(self.collection_name)
        except Exception:
            return
        if not isinstance(desc, dict):
            return
        for field in desc.get("fields") or []:
            if not isinstance(field, dict):
                continue
            if field.get("name") == "vector" or field.get("field_name") == "vector":
                params = field.get("params") or {}
                raw_dim = params.get("dim", field.get("dim"))
                if raw_dim is not None:
                    existing_dim = int(raw_dim)
                    expected_dim = int(self.embedder.dimension)
                    if existing_dim != expected_dim:
                        raise ValueError(
                            f"Milvus memory collection {self.collection_name!r} has vector dim={existing_dim}, "
                            f"but active embedder produces dim={expected_dim}. "
                            f"Use MILVUS_MEMORY_COLLECTION='{self.collection_name}_{expected_dim}d'."
                        )
                return

    def _item_to_record(self, item: MemoryItem) -> dict[str, Any]:
        vec = self.embedder.embed_passage(_memory_embedding_text(item))
        meta_envelope = {
            "session_id": item.session_id,
            "memory_key": item.memory_key,
            "summary": item.summary,
            "content_hash": item.content_hash,
            "importance": item.importance,
            "ttl_seconds": item.ttl_seconds,
            "expires_at": item.expires_at,
            "superseded_by": item.superseded_by,
            "created_at": item.created_at,
            "updated_at": item.updated_at,
            "metadata": dict(item.metadata),
        }
        return {
            "memory_id": item.memory_id,
            "vector": vec,
            "tenant_id": item.tenant_id,
            "user_id": item.user_id,
            "agent_id": item.agent_id,
            "memory_type": item.memory_type,
            "status": item.status,
            "content": _truncate_utf8(item.content, _MAX_CONTENT_BYTES),
            "metadata": _truncate_utf8(json.dumps(meta_envelope, ensure_ascii=False), _MAX_META_BYTES),
        }

    @staticmethod
    def _record_to_item(entity: dict[str, Any]) -> MemoryItem:
        raw_meta = entity.get("metadata") or "{}"
        if isinstance(raw_meta, str):
            try:
                meta_env = json.loads(raw_meta)
            except json.JSONDecodeError:
                meta_env = {}
        elif isinstance(raw_meta, dict):
            meta_env = raw_meta
        else:
            meta_env = {}

        return MemoryItem(
            memory_id=str(entity.get("memory_id", "")),
            tenant_id=str(entity.get("tenant_id", "")),
            user_id=str(entity.get("user_id", "")),
            agent_id=str(entity.get("agent_id") or "default-agent"),
            session_id=meta_env.get("session_id"),
            memory_type=str(entity.get("memory_type") or "episodic"),
            memory_key=meta_env.get("memory_key"),
            content=str(entity.get("content", "")),
            summary=str(meta_env.get("summary", "")),
            content_hash=str(meta_env.get("content_hash", "")),
            importance=float(meta_env.get("importance", 0.5)),
            ttl_seconds=meta_env.get("ttl_seconds"),
            expires_at=meta_env.get("expires_at"),
            status=str(entity.get("status") or "active"),
            superseded_by=meta_env.get("superseded_by"),
            created_at=str(meta_env.get("created_at", "")),
            updated_at=str(meta_env.get("updated_at", "")),
            metadata=dict(meta_env.get("metadata") or {}),
        )

    def upsert_memory(self, item: MemoryItem) -> None:
        record = self._item_to_record(item)
        self._client.upsert(collection_name=self.collection_name, data=[record])

    def delete_memory(self, tenant_id: str, user_id: str, memory_id: str) -> None:
        expr = build_memory_milvus_filter(
            tenant_id=tenant_id,
            user_id=user_id,
            include_inactive=True,
            memory_id=memory_id,
        )
        self._client.delete(collection_name=self.collection_name, filter=expr)

    def search(
        self,
        query: str,
        *,
        tenant_id: str,
        user_id: str,
        top_k: int = 20,
        agent_id: str | None = None,
        session_id: str | None = None,
        memory_types: list[str] | None = None,
        include_inactive: bool = False,
    ) -> list[tuple[MemoryItem, float]]:
        if not query or top_k <= 0:
            return []
        q_vec = self.embedder.embed_query(query)
        expr = build_memory_milvus_filter(
            tenant_id=tenant_id,
            user_id=user_id,
            agent_id=agent_id,
            memory_types=memory_types,
            include_inactive=include_inactive,
        )
        limit = max(top_k * 3, 50) if session_id else top_k
        raw_results = self._client.search(
            collection_name=self.collection_name,
            data=[q_vec],
            filter=expr,
            limit=limit,
            output_fields=self.OUTPUT_FIELDS,
            search_params={"metric_type": self.metric_type, "params": {}},
        )
        hits = raw_results[0] if raw_results else []
        scored: list[tuple[MemoryItem, float]] = []
        for hit in hits:
            entity = hit.get("entity") if isinstance(hit, dict) else None
            if not isinstance(entity, dict):
                continue
            item = self._record_to_item(entity)
            if item.tenant_id != tenant_id or item.user_id != user_id:
                continue
            if session_id and item.session_id != session_id:
                continue
            score = float(hit.get("distance", 0.0))
            if score > 0.0:
                scored.append((item, score))
        scored.sort(key=lambda pair: (-pair[1], pair[0].memory_id))
        return scored[:top_k]

    def list_all_memories(self, batch_size: int = 1000) -> list[MemoryItem]:
        if not self._client.has_collection(self.collection_name):
            return []
        items_by_id: dict[str, MemoryItem] = {}
        offset = 0
        limit = max(1, int(batch_size))
        while True:
            try:
                rows = self._client.query(
                    collection_name=self.collection_name,
                    filter='memory_id != ""',
                    output_fields=self.OUTPUT_FIELDS,
                    limit=limit,
                    offset=offset,
                )
            except TypeError:
                rows = self._client.query(
                    collection_name=self.collection_name,
                    filter='memory_id != ""',
                    output_fields=self.OUTPUT_FIELDS,
                )
                for row in rows or []:
                    item = self._record_to_item(row)
                    if item.memory_id:
                        items_by_id[item.memory_id] = item
                break
            if not rows:
                break
            added = 0
            for row in rows:
                item = self._record_to_item(row)
                if item.memory_id and item.memory_id not in items_by_id:
                    items_by_id[item.memory_id] = item
                    added += 1
            if len(rows) < limit or added == 0:
                break
            offset += len(rows)
        return [items_by_id[mid] for mid in sorted(items_by_id.keys())]

    def count_memories(self, tenant_id: str | None = None, user_id: str | None = None) -> int:
        expr = build_memory_milvus_filter(
            tenant_id=tenant_id,
            user_id=user_id,
            include_inactive=True,
        )
        rows = self._client.query(
            collection_name=self.collection_name,
            filter=expr or 'memory_id != ""',
            output_fields=["memory_id"],
        )
        return len(rows)

    def backend_info(self) -> dict[str, Any]:
        status = "ok"
        try:
            if not self._client.has_collection(self.collection_name):
                status = "degraded: collection missing"
        except Exception as exc:  # pragma: no cover
            status = f"degraded: {exc}"
        return {
            "backend": "milvus",
            "status": status,
            "uri": self.uri,
            "collection": self.collection_name,
            "dimension": self.embedder.dimension,
            "metric_type": self.metric_type,
        }

    def close(self) -> None:
        close_fn = getattr(self._client, "close", None)
        if callable(close_fn):
            close_fn()


def _env_first(*names: str, default: str = "") -> str:
    for name in names:
        val = os.environ.get(name)
        if val is not None and val.strip() != "":
            return val.strip()
    return default


def create_memory_vector_store_from_env(embedder: Embedder | None = None) -> MemoryVectorStore:
    """Create the dedicated MemoryVectorStore matching VECTOR_STORE_BACKEND ('memory' or 'milvus')."""
    emb = embedder or DeterministicDenseEmbedder()
    backend = _env_first("VECTOR_STORE_BACKEND", "KNOW_AI_VECTOR_STORE_BACKEND", default="memory").lower()
    if backend == "memory":
        return InMemoryMemoryVectorStore(emb)
    if backend == "milvus":
        uri = _env_first("MILVUS_URI", "KNOW_AI_MILVUS_URI", default="http://127.0.0.1:19530")
        explicit_col = _env_first("MILVUS_MEMORY_COLLECTION", "KNOW_AI_MILVUS_MEMORY_COLLECTION", default="")
        if explicit_col:
            collection = explicit_col
        elif emb.dimension != 256:
            collection = f"knowai_memories_{emb.dimension}d"
        else:
            collection = "knowai_memories"
        token = _env_first("MILVUS_TOKEN", default="")
        metric = _env_first("MILVUS_METRIC_TYPE", default="COSINE")
        return MilvusMemoryVectorStore(
            uri=uri,
            collection_name=collection,
            embedder=emb,
            token=token,
            metric_type=metric,
        )
    raise ValueError(f"Unsupported VECTOR_STORE_BACKEND {backend!r} for memory store")
