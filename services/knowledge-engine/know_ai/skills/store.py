"""Dedicated vector stores for ACL-gated Skills (strictly isolated from KB chunks & memories)."""

from __future__ import annotations

from abc import ABC, abstractmethod
import json
import os
import sys
import time
from typing import Any

from know_ai.retrieval.milvus_store import (
    _FallbackDataType,
    _PUBLIC_FALLBACK_SCOPE,
    _escape_milvus_str,
    _resolve_retry_config,
    _truncate_utf8,
)
from know_ai.retrieval.vector import DeterministicDenseEmbedder, Embedder, cosine_similarity
from know_ai.skills.models import SkillSpec

_MAX_META_BYTES = 60000


def _skill_uid(tenant_id: str, skill_id: str) -> str:
    return f"{tenant_id}::{skill_id}"


def _skill_embedding_text(skill: SkillSpec) -> str:
    parts = [skill.name, skill.description]
    if skill.triggers:
        parts.append("Triggers: " + "; ".join(skill.triggers))
    if skill.tags:
        parts.append("Tags: " + ", ".join(skill.tags))
    return "\n".join(parts)


def build_skill_milvus_filter(
    *,
    tenant_id: str | None = None,
    acl_scopes: list[str] | None = None,
    active_only: bool = True,
    skill_uid: str | None = None,
) -> str:
    """Build strict Milvus filter expression enforcing tenant, active status, and ACL scopes (no '*' bypass)."""
    clauses: list[str] = []
    if tenant_id is not None:
        clauses.append(f'tenant_id == "{_escape_milvus_str(tenant_id)}"')
    if skill_uid is not None:
        clauses.append(f'skill_uid == "{_escape_milvus_str(skill_uid)}"')
    if active_only:
        clauses.append('status == "active"')
    if acl_scopes is not None:
        cleaned = [s.strip() for s in acl_scopes if s and s.strip() and s.strip() != "*"]
        allowed = sorted(set(cleaned) | {"public", _PUBLIC_FALLBACK_SCOPE}) if cleaned else [_PUBLIC_FALLBACK_SCOPE]
        arr_items = ", ".join(f'"{_escape_milvus_str(s)}"' for s in allowed)
        clauses.append(f"array_contains_any(acl_scopes, [{arr_items}])")
    return " and ".join(clauses)


class SkillVectorStore(ABC):
    """Abstract dedicated vector store for Skills."""

    @abstractmethod
    def upsert_skill(self, skill: SkillSpec) -> None:
        ...

    @abstractmethod
    def delete_skill(self, tenant_id: str, skill_id: str) -> None:
        ...

    @abstractmethod
    def search(
        self,
        query: str,
        *,
        tenant_id: str,
        acl_scopes: list[str],
        top_k: int = 10,
    ) -> list[tuple[SkillSpec, float]]:
        ...

    def list_all_skills(self) -> list[SkillSpec]:
        return []

    def backend_info(self) -> dict[str, Any]:
        return {"backend": "memory", "status": "ok"}

    def close(self) -> None:
        return None


class InMemorySkillVectorStore(SkillVectorStore):
    """In-memory dedicated Skill vector store."""

    def __init__(self, embedder: Embedder | None = None) -> None:
        self.embedder = embedder or DeterministicDenseEmbedder()
        self._skills: dict[str, SkillSpec] = {}
        self._vectors: dict[str, list[float]] = {}

    def upsert_skill(self, skill: SkillSpec) -> None:
        uid = _skill_uid(skill.tenant_id, skill.skill_id)
        self._skills[uid] = SkillSpec.from_dict(skill.to_dict())
        self._vectors[uid] = self.embedder.embed_passage(_skill_embedding_text(skill))

    def delete_skill(self, tenant_id: str, skill_id: str) -> None:
        uid = _skill_uid(tenant_id, skill_id)
        self._skills.pop(uid, None)
        self._vectors.pop(uid, None)

    def search(
        self,
        query: str,
        *,
        tenant_id: str,
        acl_scopes: list[str],
        top_k: int = 10,
    ) -> list[tuple[SkillSpec, float]]:
        if not query or not self._skills:
            return []
        user_scopes = {s.strip() for s in (acl_scopes or []) if s and s.strip() and s.strip() != "*"}
        if not user_scopes:
            return []
        q_vec = self.embedder.embed_query(query)
        scored: list[tuple[SkillSpec, float]] = []
        for uid, skill in self._skills.items():
            if skill.tenant_id != tenant_id or skill.status != "active":
                continue
            if "public" not in skill.acl_scopes and not user_scopes.intersection(skill.acl_scopes):
                continue
            sim = cosine_similarity(q_vec, self._vectors[uid])
            if sim > 0.0:
                scored.append((skill, sim))
        scored.sort(key=lambda pair: (-pair[1], pair[0].skill_id))
        return scored[:top_k]

    def list_all_skills(self) -> list[SkillSpec]:
        return [SkillSpec.from_dict(self._skills[uid].to_dict()) for uid in sorted(self._skills.keys())]

    def backend_info(self) -> dict[str, Any]:
        return {
            "backend": "memory",
            "collection": "in_memory_skills",
            "dimension": self.embedder.dimension,
            "skills": len(self._skills),
            "status": "ok",
        }


class MilvusSkillVectorStore(SkillVectorStore):
    """Dedicated Milvus collection store for Skills (never mixes with knowai_chunks or knowai_memories)."""

    OUTPUT_FIELDS = [
        "skill_uid",
        "skill_id",
        "tenant_id",
        "status",
        "acl_scopes",
        "name",
        "description",
        "metadata",
    ]

    def __init__(
        self,
        uri: str = "http://127.0.0.1:19530",
        collection_name: str = "knowai_skills",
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
            raise ValueError("MILVUS_SKILL_COLLECTION must not be empty")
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
                    "pymilvus is required for MilvusSkillVectorStore. "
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
                    f"[know_ai] Milvus skill collection bootstrap attempt {attempt}/{retries} failed ({exc}); "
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
        schema.add_field(field_name="skill_uid", datatype=DataType.VARCHAR, is_primary=True, max_length=256)
        schema.add_field(field_name="vector", datatype=DataType.FLOAT_VECTOR, dim=self.embedder.dimension)
        schema.add_field(field_name="skill_id", datatype=DataType.VARCHAR, max_length=128)
        schema.add_field(field_name="tenant_id", datatype=DataType.VARCHAR, max_length=128)
        schema.add_field(field_name="status", datatype=DataType.VARCHAR, max_length=32)
        schema.add_field(
            field_name="acl_scopes",
            datatype=DataType.ARRAY,
            element_type=DataType.VARCHAR,
            max_capacity=64,
            max_length=128,
        )
        schema.add_field(field_name="name", datatype=DataType.VARCHAR, max_length=256)
        schema.add_field(field_name="description", datatype=DataType.VARCHAR, max_length=4096)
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
                            f"Milvus skill collection {self.collection_name!r} has vector dim={existing_dim}, "
                            f"but active embedder produces dim={expected_dim}. "
                            f"Use MILVUS_SKILL_COLLECTION='{self.collection_name}_{expected_dim}d'."
                        )
                return

    def _skill_to_record(self, skill: SkillSpec) -> dict[str, Any]:
        vec = self.embedder.embed_passage(_skill_embedding_text(skill))
        stored_scopes = list(skill.acl_scopes) if skill.acl_scopes else [_PUBLIC_FALLBACK_SCOPE]
        meta_envelope = {
            "triggers": list(skill.triggers),
            "tags": list(skill.tags),
            "input_schema": dict(skill.input_schema),
            "instructions": skill.instructions,
            "version": skill.version,
            "raw_acl_scopes": list(skill.acl_scopes),
            "content_hash": skill.content_hash,
            "created_at": skill.created_at,
            "updated_at": skill.updated_at,
            "metadata": dict(skill.metadata),
        }
        return {
            "skill_uid": _skill_uid(skill.tenant_id, skill.skill_id),
            "vector": vec,
            "skill_id": skill.skill_id,
            "tenant_id": skill.tenant_id,
            "status": skill.status,
            "acl_scopes": stored_scopes,
            "name": _truncate_utf8(skill.name, 250),
            "description": _truncate_utf8(skill.description, 4000),
            "metadata": _truncate_utf8(json.dumps(meta_envelope, ensure_ascii=False), _MAX_META_BYTES),
        }

    @staticmethod
    def _record_to_skill(entity: dict[str, Any]) -> SkillSpec:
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

        stored_scopes = list(entity.get("acl_scopes") or [])
        acl_scopes = meta_env.get("raw_acl_scopes")
        if acl_scopes is None:
            acl_scopes = [s for s in stored_scopes if s != _PUBLIC_FALLBACK_SCOPE]

        return SkillSpec(
            skill_id=str(entity.get("skill_id", "")),
            tenant_id=str(entity.get("tenant_id", "")),
            name=str(entity.get("name", "")),
            description=str(entity.get("description", "")),
            triggers=list(meta_env.get("triggers") or []),
            tags=list(meta_env.get("tags") or []),
            input_schema=dict(meta_env.get("input_schema") or {}),
            instructions=str(meta_env.get("instructions") or entity.get("description") or ""),
            version=str(meta_env.get("version") or "1.0.0"),
            acl_scopes=list(acl_scopes) or ["public"],
            status=str(entity.get("status") or "active"),
            content_hash=str(meta_env.get("content_hash") or ""),
            created_at=str(meta_env.get("created_at") or ""),
            updated_at=str(meta_env.get("updated_at") or ""),
            metadata=dict(meta_env.get("metadata") or {}),
        )

    def upsert_skill(self, skill: SkillSpec) -> None:
        self._client.upsert(collection_name=self.collection_name, data=[self._skill_to_record(skill)])

    def delete_skill(self, tenant_id: str, skill_id: str) -> None:
        expr = build_skill_milvus_filter(
            tenant_id=tenant_id,
            active_only=False,
            skill_uid=_skill_uid(tenant_id, skill_id),
        )
        self._client.delete(collection_name=self.collection_name, filter=expr)

    def search(
        self,
        query: str,
        *,
        tenant_id: str,
        acl_scopes: list[str],
        top_k: int = 10,
    ) -> list[tuple[SkillSpec, float]]:
        if not query or top_k <= 0:
            return []
        user_scopes = [s.strip() for s in (acl_scopes or []) if s and s.strip() and s.strip() != "*"]
        if not user_scopes:
            return []
        q_vec = self.embedder.embed_query(query)
        expr = build_skill_milvus_filter(
            tenant_id=tenant_id,
            acl_scopes=user_scopes,
            active_only=True,
        )
        raw_results = self._client.search(
            collection_name=self.collection_name,
            data=[q_vec],
            filter=expr,
            limit=top_k,
            output_fields=self.OUTPUT_FIELDS,
            search_params={"metric_type": self.metric_type, "params": {}},
        )
        hits = raw_results[0] if raw_results else []
        scored: list[tuple[SkillSpec, float]] = []
        for hit in hits:
            entity = hit.get("entity") if isinstance(hit, dict) else None
            if not isinstance(entity, dict):
                continue
            skill = self._record_to_skill(entity)
            score = float(hit.get("distance", 0.0))
            if score > 0.0:
                scored.append((skill, score))
        scored.sort(key=lambda pair: (-pair[1], pair[0].skill_id))
        return scored[:top_k]

    def list_all_skills(self, batch_size: int = 1000) -> list[SkillSpec]:
        if not self._client.has_collection(self.collection_name):
            return []
        skills_by_uid: dict[str, SkillSpec] = {}
        offset = 0
        limit = max(1, int(batch_size))
        while True:
            try:
                rows = self._client.query(
                    collection_name=self.collection_name,
                    filter='skill_uid != ""',
                    output_fields=self.OUTPUT_FIELDS,
                    limit=limit,
                    offset=offset,
                )
            except TypeError:
                rows = self._client.query(
                    collection_name=self.collection_name,
                    filter='skill_uid != ""',
                    output_fields=self.OUTPUT_FIELDS,
                )
                for row in rows or []:
                    sk = self._record_to_skill(row)
                    skills_by_uid[_skill_uid(sk.tenant_id, sk.skill_id)] = sk
                break
            if not rows:
                break
            added = 0
            for row in rows:
                sk = self._record_to_skill(row)
                uid = _skill_uid(sk.tenant_id, sk.skill_id)
                if uid not in skills_by_uid:
                    skills_by_uid[uid] = sk
                    added += 1
            if len(rows) < limit or added == 0:
                break
            offset += len(rows)
        return [skills_by_uid[k] for k in sorted(skills_by_uid.keys())]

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


def create_skill_vector_store_from_env(embedder: Embedder | None = None) -> SkillVectorStore:
    """Create the dedicated SkillVectorStore matching VECTOR_STORE_BACKEND ('memory' or 'milvus')."""
    emb = embedder or DeterministicDenseEmbedder()
    backend = _env_first("VECTOR_STORE_BACKEND", "KNOW_AI_VECTOR_STORE_BACKEND", default="memory").lower()
    if backend == "memory":
        return InMemorySkillVectorStore(emb)
    if backend == "milvus":
        uri = _env_first("MILVUS_URI", "KNOW_AI_MILVUS_URI", default="http://127.0.0.1:19530")
        explicit_col = _env_first("MILVUS_SKILL_COLLECTION", "KNOW_AI_MILVUS_SKILL_COLLECTION", default="")
        if explicit_col:
            collection = explicit_col
        elif emb.dimension != 256:
            collection = f"knowai_skills_{emb.dimension}d"
        else:
            collection = "knowai_skills"
        token = _env_first("MILVUS_TOKEN", default="")
        metric = _env_first("MILVUS_METRIC_TYPE", default="COSINE")
        return MilvusSkillVectorStore(
            uri=uri,
            collection_name=collection,
            embedder=emb,
            token=token,
            metric_type=metric,
        )
    raise ValueError(f"Unsupported VECTOR_STORE_BACKEND {backend!r} for skill store")
