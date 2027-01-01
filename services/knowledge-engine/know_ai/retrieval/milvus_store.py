"""Production Milvus VectorStore adapter backed by pymilvus MilvusClient."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import sys
import time
from typing import Any, Callable

from know_ai.models import CompiledChunk, is_expired_at
from know_ai.retrieval.vector import DeterministicDenseEmbedder, Embedder, VectorStore

_PUBLIC_FALLBACK_SCOPE = "__public__"
_MAX_TEXT_BYTES = 60000
_MAX_META_BYTES = 60000


def _escape_milvus_str(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _truncate_utf8(value: str, max_bytes: int) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def build_milvus_filter(
    *,
    tenant_id: str | None = None,
    acl_scopes: list[str] | None = None,
    include_deprecated: bool = False,
    doc_id: str | None = None,
) -> str:
    """Build a strict Milvus boolean filter expression enforcing tenant, ACL, and lifecycle isolation."""
    clauses: list[str] = []

    if tenant_id is not None:
        clauses.append(f'tenant_id == "{_escape_milvus_str(tenant_id)}"')

    if doc_id is not None:
        clauses.append(f'doc_id == "{_escape_milvus_str(doc_id)}"')

    if not include_deprecated:
        clauses.append('lifecycle_status in ["active", "conflicted"]')

    if acl_scopes is not None:
        # Strict ACL enforcement: wildcard "*" is never accepted as a privilege bypass.
        cleaned = [s.strip() for s in acl_scopes if s and s.strip() and s.strip() != "*"]
        allowed = sorted(set(cleaned) | {"public", _PUBLIC_FALLBACK_SCOPE}) if cleaned else [_PUBLIC_FALLBACK_SCOPE]
        arr_items = ", ".join(f'"{_escape_milvus_str(s)}"' for s in allowed)
        clauses.append(f"array_contains_any(acl_scopes, [{arr_items}])")

    return " and ".join(clauses)


def _resolve_retry_config(
    connect_retries: int | None,
    connect_backoff_sec: float | None,
) -> tuple[int, float]:
    if connect_retries is None:
        raw_retries = os.environ.get("KNOW_AI_BACKEND_CONNECT_RETRIES", "12").strip()
        try:
            retries = int(raw_retries) if raw_retries else 12
        except ValueError:
            retries = 12
    else:
        retries = int(connect_retries)
    retries = max(1, retries)

    if connect_backoff_sec is None:
        raw_backoff = os.environ.get("KNOW_AI_BACKEND_CONNECT_BACKOFF_SEC", "2.0").strip()
        try:
            backoff = float(raw_backoff) if raw_backoff else 2.0
        except ValueError:
            backoff = 2.0
    else:
        backoff = float(connect_backoff_sec)
    backoff = max(0.0, backoff)
    return retries, backoff


class MilvusVectorStore(VectorStore):
    """Milvus-backed VectorStore using pymilvus MilvusClient with Strong consistency."""

    OUTPUT_FIELDS = [
        "chunk_id",
        "doc_id",
        "doc_family",
        "tenant_id",
        "acl_scopes",
        "lifecycle_status",
        "version",
        "section_path",
        "text",
        "metadata",
    ]

    def __init__(
        self,
        uri: str = "http://127.0.0.1:19530",
        collection_name: str = "knowai_chunks",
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
            raise ValueError("MILVUS_COLLECTION must not be empty")
        self.embedder = embedder or DeterministicDenseEmbedder()
        self.token = token if token is not None else os.environ.get("MILVUS_TOKEN", "")
        self.metric_type = metric_type.upper()
        if self.metric_type not in {"COSINE", "IP"}:
            raise ValueError(f"Unsupported Milvus metric_type {metric_type!r}; expected 'COSINE' or 'IP'")
        self.index_type = index_type.upper()

        retries, backoff_sec = _resolve_retry_config(connect_retries, connect_backoff_sec)
        milvus_client_cls: Any = None
        if client is None:
            try:
                from pymilvus import MilvusClient

                milvus_client_cls = MilvusClient
            except ImportError as exc:
                raise RuntimeError(
                    "pymilvus is required for VECTOR_STORE_BACKEND=milvus. "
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
                    f"[know_ai] Milvus bootstrap attempt {attempt}/{retries} failed ({exc}); "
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

        # Lazy import DataType only when using a real pymilvus schema builder
        try:
            from pymilvus import DataType
        except ImportError:
            # Support lightweight fake clients in unit tests without pymilvus installed
            DataType = _FallbackDataType  # type: ignore[assignment]

        schema = self._client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field(field_name="chunk_id", datatype=DataType.VARCHAR, is_primary=True, max_length=256)
        schema.add_field(field_name="vector", datatype=DataType.FLOAT_VECTOR, dim=self.embedder.dimension)
        schema.add_field(field_name="doc_id", datatype=DataType.VARCHAR, max_length=256)
        schema.add_field(field_name="doc_family", datatype=DataType.VARCHAR, max_length=256)
        schema.add_field(field_name="tenant_id", datatype=DataType.VARCHAR, max_length=128)
        schema.add_field(
            field_name="acl_scopes",
            datatype=DataType.ARRAY,
            element_type=DataType.VARCHAR,
            max_capacity=64,
            max_length=128,
        )
        schema.add_field(field_name="lifecycle_status", datatype=DataType.VARCHAR, max_length=32)
        schema.add_field(field_name="version", datatype=DataType.VARCHAR, max_length=64)
        schema.add_field(field_name="section_path", datatype=DataType.VARCHAR, max_length=1024)
        schema.add_field(field_name="text", datatype=DataType.VARCHAR, max_length=65535)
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
                        emb_model = self.embedder.backend_info().get("model", "embedder")
                        raise ValueError(
                            f"Milvus collection {self.collection_name!r} has vector dim={existing_dim}, "
                            f"but active embedder ({emb_model}) produces dim={expected_dim}. "
                            f"Use a dimension-specific MILVUS_COLLECTION (e.g. '{self.collection_name}_{expected_dim}d') "
                            f"or recreate the collection."
                        )
                return

    def _chunk_to_record(self, ch: CompiledChunk, vector: list[float] | None = None) -> dict[str, Any]:
        if vector is None:
            content = f"{ch.section_path}\n{ch.text}"
            vec = self.embedder.embed_passage(content)
        else:
            vec = vector
        stored_scopes = list(ch.acl_scopes) if ch.acl_scopes else [_PUBLIC_FALLBACK_SCOPE]
        raw_meta = dict(ch.metadata or {})
        meta_envelope = {
            "kb_id": ch.kb_id or "default",
            "chunk_type": ch.chunk_type,
            "effective_at": ch.effective_at,
            "expires_at": ch.expires_at,
            "content_hash": ch.content_hash,
            "entities": list(ch.entities),
            "conflict_doc_ids": list(ch.conflict_doc_ids),
            "raw_acl_scopes": list(ch.acl_scopes),
            "source": ch.source or str(raw_meta.get("source") or ""),
            "title": str(raw_meta.get("title") or ch.section_path or ch.doc_id),
            "updated_at": str(raw_meta.get("updated_at") or ch.effective_at or ""),
            "metadata": raw_meta,
        }
        return {
            "chunk_id": ch.chunk_id,
            "vector": vec,
            "doc_id": ch.doc_id,
            "doc_family": ch.doc_family,
            "tenant_id": ch.tenant_id,
            "acl_scopes": stored_scopes,
            "lifecycle_status": ch.lifecycle_status,
            "version": ch.version,
            "section_path": _truncate_utf8(ch.section_path or "", 1000),
            "text": _truncate_utf8(ch.text, _MAX_TEXT_BYTES),
            "metadata": _truncate_utf8(json.dumps(meta_envelope, ensure_ascii=False), _MAX_META_BYTES),
        }

    @staticmethod
    def _record_to_chunk(entity: dict[str, Any]) -> CompiledChunk:
        raw_meta = entity.get("metadata") or "{}"
        if isinstance(raw_meta, str):
            try:
                meta_envelope = json.loads(raw_meta)
            except json.JSONDecodeError:
                meta_envelope = {}
        elif isinstance(raw_meta, dict):
            meta_envelope = raw_meta
        else:
            meta_envelope = {}

        stored_scopes = list(entity.get("acl_scopes") or [])
        acl_scopes = meta_envelope.get("raw_acl_scopes")
        if acl_scopes is None:
            acl_scopes = [s for s in stored_scopes if s != _PUBLIC_FALLBACK_SCOPE]

        chunk_meta = dict(meta_envelope.get("metadata") or {})
        if meta_envelope.get("title") and "title" not in chunk_meta:
            chunk_meta["title"] = str(meta_envelope["title"])
        if meta_envelope.get("updated_at") and "updated_at" not in chunk_meta:
            chunk_meta["updated_at"] = str(meta_envelope["updated_at"])

        return CompiledChunk(
            chunk_id=str(entity.get("chunk_id", "")),
            doc_id=str(entity.get("doc_id", "")),
            doc_family=str(entity.get("doc_family") or entity.get("doc_id", "")),
            tenant_id=str(entity.get("tenant_id", "")),
            kb_id=str(meta_envelope.get("kb_id") or chunk_meta.get("kb_id") or "default"),
            acl_scopes=list(acl_scopes),
            version=str(entity.get("version", "v1.0")),
            effective_at=str(meta_envelope.get("effective_at", "")),
            expires_at=meta_envelope.get("expires_at"),
            content_hash=str(meta_envelope.get("content_hash", "")),
            section_path=str(entity.get("section_path", "")),
            chunk_type=str(meta_envelope.get("chunk_type", "text")),
            text=str(entity.get("text", "")),
            source=str(meta_envelope.get("source") or chunk_meta.get("source") or ""),
            entities=list(meta_envelope.get("entities") or []),
            lifecycle_status=str(entity.get("lifecycle_status", "active")),
            conflict_doc_ids=list(meta_envelope.get("conflict_doc_ids") or []),
            metadata=chunk_meta,
        )

    def upsert_chunks(self, chunks: list[CompiledChunk]) -> None:
        if not chunks:
            return
        # Guarantee idempotency: replace all prior chunks per (tenant_id, doc_id) so shrinking
        # or re-ingested docs never leave stale or duplicate chunks behind.
        doc_keys = sorted({(ch.tenant_id, ch.doc_id) for ch in chunks})
        for tenant_id, doc_id in doc_keys:
            self.delete_doc(tenant_id, doc_id)

        contents = [f"{ch.section_path}\n{ch.text}" for ch in chunks]
        vectors = self.embedder.embed_passages(contents)
        records = [self._chunk_to_record(ch, vector=vec) for ch, vec in zip(chunks, vectors)]
        self._client.upsert(collection_name=self.collection_name, data=records)

    def delete_doc(self, tenant_id: str, doc_id: str) -> None:
        expr = f'tenant_id == "{_escape_milvus_str(tenant_id)}" and doc_id == "{_escape_milvus_str(doc_id)}"'
        self._client.delete(collection_name=self.collection_name, filter=expr)

    def delete_document(self, doc_id: str, tenant_id: str | None = None) -> None:
        if tenant_id:
            self.delete_doc(tenant_id, doc_id)
            return
        expr = f'doc_id == "{_escape_milvus_str(doc_id)}"'
        self._client.delete(collection_name=self.collection_name, filter=expr)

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
        if not query or top_k <= 0:
            return []
        kb_filter = {k.strip() for k in (kb_ids or []) if k and k.strip()}
        ref_now = reference_time or datetime.now(timezone.utc)
        q_vec = self.embedder.embed_query(query)
        expr = build_milvus_filter(
            tenant_id=tenant_id,
            acl_scopes=acl_scopes,
            include_deprecated=include_deprecated,
        )

        # Fetch generous headroom when KB scoping, expiration checks, or Python predicates post-filter candidates
        if kb_filter:
            limit = max(top_k * 10, 500)
        elif predicate is not None or not include_deprecated:
            limit = max(top_k, top_k * 2)
        else:
            limit = top_k
        raw_results = self._client.search(
            collection_name=self.collection_name,
            data=[q_vec],
            filter=expr,
            limit=limit,
            output_fields=self.OUTPUT_FIELDS,
            search_params={"metric_type": self.metric_type, "params": {}},
        )
        hits = raw_results[0] if raw_results else []
        scored: list[tuple[CompiledChunk, float]] = []
        for hit in hits:
            entity = hit.get("entity") if isinstance(hit, dict) else None
            if not isinstance(entity, dict):
                continue
            chunk = self._record_to_chunk(entity)
            if not chunk.chunk_id and hit.get("id"):
                chunk.chunk_id = str(hit["id"])
            if kb_filter and (chunk.kb_id or "default") not in kb_filter:
                continue
            if not include_deprecated and is_expired_at(chunk.expires_at, ref_now):
                continue
            if predicate is not None and not predicate(chunk):
                continue
            score = float(hit.get("distance", 0.0))
            if score > 0.0:
                scored.append((chunk, score))

        scored.sort(key=lambda item: (-item[1], item[0].chunk_id))
        return scored[:top_k]

    def list_all_chunks(self, batch_size: int = 1000) -> list[CompiledChunk]:
        """Load all persisted CompiledChunks from Milvus using paginated queries."""
        if not self._client.has_collection(self.collection_name):
            return []
        chunks_by_id: dict[str, CompiledChunk] = {}
        offset = 0
        limit = max(1, int(batch_size))
        while True:
            try:
                rows = self._client.query(
                    collection_name=self.collection_name,
                    filter='chunk_id != ""',
                    output_fields=self.OUTPUT_FIELDS,
                    limit=limit,
                    offset=offset,
                )
            except TypeError:
                rows = self._client.query(
                    collection_name=self.collection_name,
                    filter='chunk_id != ""',
                    output_fields=self.OUTPUT_FIELDS,
                )
                for row in rows or []:
                    ch = self._record_to_chunk(row)
                    if ch.chunk_id:
                        chunks_by_id[ch.chunk_id] = ch
                break
            if not rows:
                break
            added = 0
            for row in rows:
                ch = self._record_to_chunk(row)
                if ch.chunk_id and ch.chunk_id not in chunks_by_id:
                    chunks_by_id[ch.chunk_id] = ch
                    added += 1
            if len(rows) < limit or added == 0:
                break
            offset += len(rows)
        return [chunks_by_id[cid] for cid in sorted(chunks_by_id.keys())]

    def count_chunks(self, tenant_id: str | None = None, doc_id: str | None = None) -> int:
        expr = build_milvus_filter(
            tenant_id=tenant_id,
            acl_scopes=None,
            include_deprecated=True,
            doc_id=doc_id,
        )
        rows = self._client.query(
            collection_name=self.collection_name,
            filter=expr or 'chunk_id != ""',
            output_fields=["chunk_id"],
        )
        return len(rows)

    def backend_info(self) -> dict[str, Any]:
        status = "ok"
        try:
            has_col = bool(self._client.has_collection(self.collection_name))
            if not has_col:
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


class _FallbackDataType:
    VARCHAR = "VARCHAR"
    FLOAT_VECTOR = "FLOAT_VECTOR"
    ARRAY = "ARRAY"
