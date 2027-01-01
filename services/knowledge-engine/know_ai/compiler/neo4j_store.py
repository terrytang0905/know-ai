"""Production Neo4j GraphStore adapter backed by the official neo4j Python driver."""

from __future__ import annotations

from collections import defaultdict, deque
import json
import os
import sys
import time
from typing import Any

from know_ai.compiler.ontology import GraphStore, InMemoryGraphStore
from know_ai.models import DEFAULT_KB_ID, EntityNode, KnowledgeBase, RelationEdge, VALID_RELATION_TYPES
from know_ai.text import normalize_entity_key


def _entity_uid(tenant_id: str, entity_id: str) -> str:
    return f"{tenant_id}::{entity_id}"


def _chunk_uid(tenant_id: str, chunk_id: str) -> str:
    return f"{tenant_id}::{chunk_id}"


def _kb_uid(tenant_id: str, kb_id: str) -> str:
    return f"{tenant_id}::{kb_id}"


def _memory_uid(tenant_id: str, user_id: str, memory_id: str) -> str:
    return f"{tenant_id}::{user_id}::{memory_id}"


def _skill_uid(tenant_id: str, skill_id: str) -> str:
    return f"{tenant_id}::{skill_id}"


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


class Neo4jGraphStore(GraphStore):
    """Neo4j-backed GraphStore with tenant-scoped constraints, idempotent doc writes, and Cypher 1-2 hop traversal."""

    def __init__(
        self,
        uri: str = "bolt://127.0.0.1:7687",
        *,
        user: str = "neo4j",
        password: str = "",
        database: str | None = None,
        driver: Any | None = None,
        connect_retries: int | None = None,
        connect_backoff_sec: float | None = None,
    ) -> None:
        self.uri = uri.strip()
        if not self.uri:
            raise ValueError("NEO4J_URI must not be empty")
        self.user = user.strip()
        self.database = database

        retries, backoff_sec = _resolve_retry_config(connect_retries, connect_backoff_sec)
        graph_database_cls: Any = None
        if driver is None:
            try:
                from neo4j import GraphDatabase

                graph_database_cls = GraphDatabase
            except ImportError as exc:
                raise RuntimeError(
                    "neo4j driver is required for GRAPH_STORE_BACKEND=neo4j. "
                    "Install with: uv pip install -e '.[infra]'"
                ) from exc

        auth = (self.user, password) if (self.user and password) else None
        last_exc: Exception | None = None
        for attempt in range(1, retries + 1):
            created_locally = False
            try:
                if driver is not None:
                    self._driver = driver
                else:
                    self._driver = graph_database_cls.driver(self.uri, auth=auth)
                    created_locally = True
                self._ensure_schema()
                return
            except Exception as exc:
                last_exc = exc
                if created_locally:
                    close_fn = getattr(self._driver, "close", None)
                    if callable(close_fn):
                        try:
                            close_fn()
                        except Exception:
                            pass
                if attempt >= retries:
                    raise
                delay = min(backoff_sec * attempt, 10.0)
                print(
                    f"[know_ai] Neo4j bootstrap attempt {attempt}/{retries} failed ({exc}); "
                    f"retrying in {delay:.1f}s...",
                    file=sys.stderr,
                    flush=True,
                )
                if delay > 0:
                    time.sleep(delay)
        if last_exc is not None:  # pragma: no cover
            raise last_exc

    def _run(self, query: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        session_kwargs: dict[str, Any] = {}
        if self.database:
            session_kwargs["database"] = self.database
        with self._driver.session(**session_kwargs) as session:
            result = session.run(query, params or {})
            return [dict(record) for record in result]

    def _ensure_schema(self) -> None:
        # Single-property uniqueness constraints are supported across all Neo4j Community editions.
        statements = [
            "CREATE CONSTRAINT knowai_entity_uid IF NOT EXISTS FOR (e:Entity) REQUIRE e.uid IS UNIQUE",
            "CREATE CONSTRAINT knowai_chunk_uid IF NOT EXISTS FOR (c:Chunk) REQUIRE c.uid IS UNIQUE",
            "CREATE CONSTRAINT knowai_ontology_term_uid IF NOT EXISTS FOR (o:OntologyTerm) REQUIRE o.uid IS UNIQUE",
            "CREATE CONSTRAINT knowai_kb_uid IF NOT EXISTS FOR (k:KnowledgeBase) REQUIRE k.uid IS UNIQUE",
            "CREATE CONSTRAINT knowai_memory_uid IF NOT EXISTS FOR (m:Memory) REQUIRE m.uid IS UNIQUE",
            "CREATE CONSTRAINT knowai_skill_uid IF NOT EXISTS FOR (s:Skill) REQUIRE s.uid IS UNIQUE",
            "CREATE INDEX knowai_entity_tenant_idx IF NOT EXISTS FOR (e:Entity) ON (e.tenant_id, e.entity_id)",
            "CREATE INDEX knowai_chunk_doc_idx IF NOT EXISTS FOR (c:Chunk) ON (c.tenant_id, c.doc_id)",
            "CREATE INDEX knowai_ontology_term_tenant_idx IF NOT EXISTS FOR (o:OntologyTerm) ON (o.tenant_id, o.entity_id)",
            "CREATE INDEX knowai_kb_tenant_idx IF NOT EXISTS FOR (k:KnowledgeBase) ON (k.tenant_id, k.kb_id)",
            "CREATE INDEX knowai_memory_tenant_user_idx IF NOT EXISTS FOR (m:Memory) ON (m.tenant_id, m.user_id, m.memory_id)",
            "CREATE INDEX knowai_skill_tenant_idx IF NOT EXISTS FOR (s:Skill) ON (s.tenant_id, s.skill_id)",
        ]
        for stmt in statements:
            self._run(stmt)

    def upsert_ontology_terms(self, tenant_id: str, terms: list[dict[str, Any]]) -> None:
        for item in terms:
            name = str(item["name"]).strip()
            eid = str(item.get("entity_id") or name).strip()
            etype = str(item.get("entity_type") or "Entity").strip()
            aliases = sorted({str(a).strip() for a in (item.get("aliases") or []) if str(a).strip()})
            uid = _entity_uid(tenant_id, eid)
            self._run(
                """
                MERGE (o:OntologyTerm {uid: $uid})
                ON CREATE SET
                    o.tenant_id = $tenant_id,
                    o.entity_id = $entity_id,
                    o.name = $name,
                    o.entity_type = $entity_type,
                    o.aliases = $aliases
                ON MATCH SET
                    o.name = $name,
                    o.entity_type = CASE
                        WHEN $entity_type <> '' THEN $entity_type
                        ELSE coalesce(o.entity_type, 'Entity')
                    END,
                    o.aliases = [x IN coalesce(o.aliases, []) WHERE NOT x IN $aliases] + $aliases
                """,
                {
                    "uid": uid,
                    "tenant_id": tenant_id,
                    "entity_id": eid,
                    "name": name,
                    "entity_type": etype or "Entity",
                    "aliases": aliases,
                },
            )
            self.upsert_entity(
                EntityNode(
                    entity_id=eid,
                    name=name,
                    entity_type=etype or "Entity",
                    aliases=aliases,
                    tenant_id=tenant_id,
                )
            )

    def load_ontology_terms(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        if tenant_id:
            rows = self._run(
                """
                MATCH (o:OntologyTerm {tenant_id: $tenant_id})
                RETURN o.tenant_id AS tenant_id, o.entity_id AS entity_id, o.name AS name,
                       coalesce(o.entity_type, 'Entity') AS entity_type, coalesce(o.aliases, []) AS aliases
                ORDER BY o.tenant_id, o.entity_id
                """,
                {"tenant_id": tenant_id},
            )
        else:
            rows = self._run(
                """
                MATCH (o:OntologyTerm)
                RETURN o.tenant_id AS tenant_id, o.entity_id AS entity_id, o.name AS name,
                       coalesce(o.entity_type, 'Entity') AS entity_type, coalesce(o.aliases, []) AS aliases
                ORDER BY o.tenant_id, o.entity_id
                """
            )
        terms: list[dict[str, Any]] = []
        for row in rows:
            eid = str(row.get("entity_id") or "").strip()
            tid = str(row.get("tenant_id") or "").strip()
            if not eid or not tid:
                continue
            terms.append(
                {
                    "tenant_id": tid,
                    "entity_id": eid,
                    "name": str(row.get("name") or eid).strip(),
                    "entity_type": str(row.get("entity_type") or "Entity").strip(),
                    "aliases": [str(a).strip() for a in (row.get("aliases") or []) if str(a).strip()],
                }
            )
        return terms

    def upsert_kb(self, kb: KnowledgeBase) -> None:
        uid = _kb_uid(kb.tenant_id, kb.kb_id)
        self._run(
            """
            MERGE (k:KnowledgeBase {uid: $uid})
            ON CREATE SET
                k.tenant_id = $tenant_id,
                k.kb_id = $kb_id,
                k.name = $name,
                k.description = $description,
                k.default_acl_scopes = $default_acl_scopes,
                k.source_tags = $source_tags,
                k.created_at = $created_at,
                k.updated_at = $updated_at,
                k.status = $status
            ON MATCH SET
                k.name = $name,
                k.description = $description,
                k.default_acl_scopes = $default_acl_scopes,
                k.source_tags = $source_tags,
                k.updated_at = $updated_at,
                k.status = $status
            """,
            {
                "uid": uid,
                "tenant_id": kb.tenant_id,
                "kb_id": kb.kb_id,
                "name": kb.name,
                "description": kb.description,
                "default_acl_scopes": list(kb.default_acl_scopes),
                "source_tags": list(kb.source_tags),
                "created_at": kb.created_at,
                "updated_at": kb.updated_at,
                "status": kb.status,
            },
        )

    def delete_kb(self, tenant_id: str, kb_id: str) -> None:
        uid = _kb_uid(tenant_id, kb_id)
        self._run(
            """
            MATCH (k:KnowledgeBase {uid: $uid})
            DETACH DELETE k
            """,
            {"uid": uid},
        )

    def list_kbs(self, tenant_id: str | None = None) -> list[KnowledgeBase]:
        if tenant_id:
            rows = self._run(
                """
                MATCH (k:KnowledgeBase {tenant_id: $tenant_id})
                RETURN k.tenant_id AS tenant_id, k.kb_id AS kb_id, k.name AS name,
                       coalesce(k.description, '') AS description,
                       coalesce(k.default_acl_scopes, ['public']) AS default_acl_scopes,
                       coalesce(k.source_tags, []) AS source_tags,
                       coalesce(k.created_at, '') AS created_at,
                       coalesce(k.updated_at, '') AS updated_at,
                       coalesce(k.status, 'active') AS status
                ORDER BY k.tenant_id, k.kb_id
                """,
                {"tenant_id": tenant_id},
            )
        else:
            rows = self._run(
                """
                MATCH (k:KnowledgeBase)
                RETURN k.tenant_id AS tenant_id, k.kb_id AS kb_id, k.name AS name,
                       coalesce(k.description, '') AS description,
                       coalesce(k.default_acl_scopes, ['public']) AS default_acl_scopes,
                       coalesce(k.source_tags, []) AS source_tags,
                       coalesce(k.created_at, '') AS created_at,
                       coalesce(k.updated_at, '') AS updated_at,
                       coalesce(k.status, 'active') AS status
                ORDER BY k.tenant_id, k.kb_id
                """
            )
        out: list[KnowledgeBase] = []
        for row in rows:
            tid = str(row.get("tenant_id") or "").strip()
            kid = str(row.get("kb_id") or "").strip()
            if not tid or not kid:
                continue
            out.append(
                KnowledgeBase(
                    kb_id=kid,
                    tenant_id=tid,
                    name=str(row.get("name") or kid),
                    description=str(row.get("description") or ""),
                    default_acl_scopes=[str(s) for s in (row.get("default_acl_scopes") or ["public"])],
                    source_tags=[str(t) for t in (row.get("source_tags") or [])],
                    created_at=str(row.get("created_at") or ""),
                    updated_at=str(row.get("updated_at") or ""),
                    status=str(row.get("status") or "active"),
                )
            )
        return out

    def upsert_memory(self, item: dict[str, Any]) -> None:
        tid = str(item.get("tenant_id") or "").strip()
        uid = str(item.get("user_id") or "").strip()
        mid = str(item.get("memory_id") or "").strip()
        if not tid or not uid or not mid:
            return
        muid = _memory_uid(tid, uid, mid)
        meta_json = json.dumps(dict(item.get("metadata") or {}), ensure_ascii=False)
        self._run(
            """
            MERGE (m:Memory {uid: $uid})
            SET
                m.tenant_id = $tenant_id,
                m.user_id = $user_id,
                m.memory_id = $memory_id,
                m.agent_id = $agent_id,
                m.session_id = $session_id,
                m.memory_type = $memory_type,
                m.memory_key = $memory_key,
                m.content = $content,
                m.summary = $summary,
                m.content_hash = $content_hash,
                m.importance = $importance,
                m.ttl_seconds = $ttl_seconds,
                m.expires_at = $expires_at,
                m.status = $status,
                m.superseded_by = $superseded_by,
                m.created_at = $created_at,
                m.updated_at = $updated_at,
                m.metadata_json = $metadata_json
            """,
            {
                "uid": muid,
                "tenant_id": tid,
                "user_id": uid,
                "memory_id": mid,
                "agent_id": str(item.get("agent_id") or "default-agent"),
                "session_id": item.get("session_id"),
                "memory_type": str(item.get("memory_type") or "episodic"),
                "memory_key": item.get("memory_key"),
                "content": str(item.get("content") or ""),
                "summary": str(item.get("summary") or ""),
                "content_hash": str(item.get("content_hash") or ""),
                "importance": float(item.get("importance", 0.5)),
                "ttl_seconds": item.get("ttl_seconds"),
                "expires_at": item.get("expires_at"),
                "status": str(item.get("status") or "active"),
                "superseded_by": item.get("superseded_by"),
                "created_at": str(item.get("created_at") or ""),
                "updated_at": str(item.get("updated_at") or ""),
                "metadata_json": meta_json,
            },
        )

    def link_memory_supersedes(self, tenant_id: str, user_id: str, newer_memory_id: str, older_memory_id: str) -> None:
        if not tenant_id or not user_id or not newer_memory_id or not older_memory_id:
            return
        self._run(
            """
            MATCH (n:Memory {uid: $newer_uid})
            MATCH (o:Memory {uid: $older_uid})
            MERGE (n)-[r:SUPERSEDES {tenant_id: $tenant_id, user_id: $user_id}]->(o)
            """,
            {
                "newer_uid": _memory_uid(tenant_id, user_id, newer_memory_id),
                "older_uid": _memory_uid(tenant_id, user_id, older_memory_id),
                "tenant_id": tenant_id,
                "user_id": user_id,
            },
        )

    def delete_memory(self, tenant_id: str, user_id: str, memory_id: str) -> None:
        muid = _memory_uid(tenant_id, user_id, memory_id)
        self._run(
            """
            MATCH (m:Memory {uid: $uid})
            DETACH DELETE m
            """,
            {"uid": muid},
        )

    def list_memories(self, tenant_id: str | None = None, user_id: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if tenant_id:
            clauses.append("m.tenant_id = $tenant_id")
            params["tenant_id"] = tenant_id
        if user_id:
            clauses.append("m.user_id = $user_id")
            params["user_id"] = user_id
        where_clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._run(
            f"""
            MATCH (m:Memory)
            {where_clause}
            RETURN m.memory_id AS memory_id, m.tenant_id AS tenant_id, m.user_id AS user_id,
                   coalesce(m.agent_id, 'default-agent') AS agent_id,
                   m.session_id AS session_id,
                   coalesce(m.memory_type, 'episodic') AS memory_type,
                   m.memory_key AS memory_key,
                   coalesce(m.content, '') AS content,
                   coalesce(m.summary, '') AS summary,
                   coalesce(m.content_hash, '') AS content_hash,
                   coalesce(m.importance, 0.5) AS importance,
                   m.ttl_seconds AS ttl_seconds,
                   m.expires_at AS expires_at,
                   coalesce(m.status, 'active') AS status,
                   m.superseded_by AS superseded_by,
                   coalesce(m.created_at, '') AS created_at,
                   coalesce(m.updated_at, '') AS updated_at,
                   coalesce(m.metadata_json, '{{}}') AS metadata_json
            ORDER BY m.tenant_id, m.user_id, m.memory_id
            """,
            params,
        )
        out: list[dict[str, Any]] = []
        for row in rows:
            mid = str(row.get("memory_id") or "").strip()
            tid = str(row.get("tenant_id") or "").strip()
            uid = str(row.get("user_id") or "").strip()
            if not mid or not tid or not uid:
                continue
            raw_meta = row.get("metadata_json") or "{}"
            try:
                meta = json.loads(raw_meta) if isinstance(raw_meta, str) else dict(raw_meta or {})
            except json.JSONDecodeError:
                meta = {}
            out.append(
                {
                    "memory_id": mid,
                    "tenant_id": tid,
                    "user_id": uid,
                    "agent_id": str(row.get("agent_id") or "default-agent"),
                    "session_id": row.get("session_id"),
                    "memory_type": str(row.get("memory_type") or "episodic"),
                    "memory_key": row.get("memory_key"),
                    "content": str(row.get("content") or ""),
                    "summary": str(row.get("summary") or ""),
                    "content_hash": str(row.get("content_hash") or ""),
                    "importance": float(row.get("importance", 0.5)),
                    "ttl_seconds": row.get("ttl_seconds"),
                    "expires_at": row.get("expires_at"),
                    "status": str(row.get("status") or "active"),
                    "superseded_by": row.get("superseded_by"),
                    "created_at": str(row.get("created_at") or ""),
                    "updated_at": str(row.get("updated_at") or ""),
                    "metadata": meta,
                }
            )
        return out

    def upsert_skill(self, item: dict[str, Any]) -> None:
        tid = str(item.get("tenant_id") or "").strip()
        sid = str(item.get("skill_id") or "").strip()
        if not tid or not sid:
            return
        suid = _skill_uid(tid, sid)
        self._run(
            """
            MERGE (s:Skill {uid: $uid})
            SET
                s.tenant_id = $tenant_id,
                s.skill_id = $skill_id,
                s.name = $name,
                s.description = $description,
                s.triggers = $triggers,
                s.tags = $tags,
                s.input_schema_json = $input_schema_json,
                s.instructions = $instructions,
                s.version = $version,
                s.acl_scopes = $acl_scopes,
                s.status = $status,
                s.content_hash = $content_hash,
                s.created_at = $created_at,
                s.updated_at = $updated_at,
                s.metadata_json = $metadata_json
            """,
            {
                "uid": suid,
                "tenant_id": tid,
                "skill_id": sid,
                "name": str(item.get("name") or sid),
                "description": str(item.get("description") or ""),
                "triggers": [str(t) for t in (item.get("triggers") or [])],
                "tags": [str(t) for t in (item.get("tags") or [])],
                "input_schema_json": json.dumps(dict(item.get("input_schema") or {}), ensure_ascii=False),
                "instructions": str(item.get("instructions") or ""),
                "version": str(item.get("version") or "1.0.0"),
                "acl_scopes": [str(sc) for sc in (item.get("acl_scopes") or ["public"])],
                "status": str(item.get("status") or "active"),
                "content_hash": str(item.get("content_hash") or ""),
                "created_at": str(item.get("created_at") or ""),
                "updated_at": str(item.get("updated_at") or ""),
                "metadata_json": json.dumps(dict(item.get("metadata") or {}), ensure_ascii=False),
            },
        )

    def delete_skill(self, tenant_id: str, skill_id: str) -> None:
        suid = _skill_uid(tenant_id, skill_id)
        self._run(
            """
            MATCH (s:Skill {uid: $uid})
            DETACH DELETE s
            """,
            {"uid": suid},
        )

    def list_skills(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        if tenant_id:
            rows = self._run(
                """
                MATCH (s:Skill {tenant_id: $tenant_id})
                RETURN s.tenant_id AS tenant_id, s.skill_id AS skill_id, s.name AS name,
                       coalesce(s.description, '') AS description,
                       coalesce(s.triggers, []) AS triggers,
                       coalesce(s.tags, []) AS tags,
                       coalesce(s.input_schema_json, '{}') AS input_schema_json,
                       coalesce(s.instructions, '') AS instructions,
                       coalesce(s.version, '1.0.0') AS version,
                       coalesce(s.acl_scopes, ['public']) AS acl_scopes,
                       coalesce(s.status, 'active') AS status,
                       coalesce(s.content_hash, '') AS content_hash,
                       coalesce(s.created_at, '') AS created_at,
                       coalesce(s.updated_at, '') AS updated_at,
                       coalesce(s.metadata_json, '{}') AS metadata_json
                ORDER BY s.tenant_id, s.skill_id
                """,
                {"tenant_id": tenant_id},
            )
        else:
            rows = self._run(
                """
                MATCH (s:Skill)
                RETURN s.tenant_id AS tenant_id, s.skill_id AS skill_id, s.name AS name,
                       coalesce(s.description, '') AS description,
                       coalesce(s.triggers, []) AS triggers,
                       coalesce(s.tags, []) AS tags,
                       coalesce(s.input_schema_json, '{}') AS input_schema_json,
                       coalesce(s.instructions, '') AS instructions,
                       coalesce(s.version, '1.0.0') AS version,
                       coalesce(s.acl_scopes, ['public']) AS acl_scopes,
                       coalesce(s.status, 'active') AS status,
                       coalesce(s.content_hash, '') AS content_hash,
                       coalesce(s.created_at, '') AS created_at,
                       coalesce(s.updated_at, '') AS updated_at,
                       coalesce(s.metadata_json, '{}') AS metadata_json
                ORDER BY s.tenant_id, s.skill_id
                """
            )
        out: list[dict[str, Any]] = []
        for row in rows:
            tid = str(row.get("tenant_id") or "").strip()
            sid = str(row.get("skill_id") or "").strip()
            if not tid or not sid:
                continue
            try:
                input_schema = json.loads(row.get("input_schema_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                input_schema = {}
            try:
                metadata = json.loads(row.get("metadata_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                metadata = {}
            out.append(
                {
                    "tenant_id": tid,
                    "skill_id": sid,
                    "name": str(row.get("name") or sid),
                    "description": str(row.get("description") or ""),
                    "triggers": [str(t) for t in (row.get("triggers") or [])],
                    "tags": [str(t) for t in (row.get("tags") or [])],
                    "input_schema": input_schema if isinstance(input_schema, dict) else {},
                    "instructions": str(row.get("instructions") or ""),
                    "version": str(row.get("version") or "1.0.0"),
                    "acl_scopes": [str(sc) for sc in (row.get("acl_scopes") or ["public"])],
                    "status": str(row.get("status") or "active"),
                    "content_hash": str(row.get("content_hash") or ""),
                    "created_at": str(row.get("created_at") or ""),
                    "updated_at": str(row.get("updated_at") or ""),
                    "metadata": metadata if isinstance(metadata, dict) else {},
                }
            )
        return out

    def upsert_entity(self, node: EntityNode) -> None:
        uid = _entity_uid(node.tenant_id, node.entity_id)
        aliases = sorted({a.strip() for a in node.aliases if a and a.strip()})
        self._run(
            """
            MERGE (e:Entity {uid: $uid})
            ON CREATE SET
                e.tenant_id = $tenant_id,
                e.entity_id = $entity_id,
                e.name = $name,
                e.entity_type = $entity_type,
                e.aliases = $aliases
            ON MATCH SET
                e.name = $name,
                e.entity_type = CASE
                    WHEN (e.entity_type IS NULL OR e.entity_type = 'Entity') AND $entity_type <> ''
                    THEN $entity_type
                    ELSE e.entity_type
                END,
                e.aliases = [x IN coalesce(e.aliases, []) WHERE NOT x IN $aliases] + $aliases
            """,
            {
                "uid": uid,
                "tenant_id": node.tenant_id,
                "entity_id": node.entity_id,
                "name": node.name,
                "entity_type": node.entity_type or "Entity",
                "aliases": aliases,
            },
        )

    def upsert_edge(self, edge: RelationEdge) -> None:
        if edge.relation not in VALID_RELATION_TYPES:
            raise ValueError(f"Unsupported relation type: {edge.relation}")
        rel = edge.relation  # Validated strictly against 5-item allowlist
        src_uid = _entity_uid(edge.tenant_id, edge.source_id)
        tgt_uid = _entity_uid(edge.tenant_id, edge.target_id)
        self._run(
            f"""
            MERGE (s:Entity {{uid: $src_uid}})
            ON CREATE SET s.tenant_id = $tenant_id, s.entity_id = $src_id, s.name = $src_id, s.entity_type = 'Entity', s.aliases = []
            MERGE (t:Entity {{uid: $tgt_uid}})
            ON CREATE SET t.tenant_id = $tenant_id, t.entity_id = $tgt_id, t.name = $tgt_id, t.entity_type = 'Entity', t.aliases = []
            MERGE (s)-[r:{rel} {{tenant_id: $tenant_id, doc_id: $doc_id}}]->(t)
            ON CREATE SET r.weight = $weight
            ON MATCH SET r.weight = CASE WHEN $weight > coalesce(r.weight, 0.0) THEN $weight ELSE r.weight END
            """,
            {
                "src_uid": src_uid,
                "tgt_uid": tgt_uid,
                "src_id": edge.source_id,
                "tgt_id": edge.target_id,
                "tenant_id": edge.tenant_id,
                "doc_id": edge.doc_id,
                "weight": float(edge.weight),
            },
        )

    def link_chunk_entities(
        self,
        tenant_id: str,
        doc_id: str,
        chunk_id: str,
        entity_ids: list[str],
        kb_id: str = DEFAULT_KB_ID,
    ) -> None:
        cuid = _chunk_uid(tenant_id, chunk_id)
        entity_uids = [_entity_uid(tenant_id, eid) for eid in dict.fromkeys(entity_ids) if eid]
        self._run(
            """
            MERGE (c:Chunk {uid: $cuid})
            SET c.tenant_id = $tenant_id, c.doc_id = $doc_id, c.chunk_id = $chunk_id, c.kb_id = $kb_id
            WITH c
            OPTIONAL MATCH (c)-[old:MENTIONS]->()
            DELETE old
            WITH c
            UNWIND $entity_uids AS euid
            MATCH (e:Entity {uid: euid})
            MERGE (c)-[:MENTIONS]->(e)
            """,
            {
                "cuid": cuid,
                "tenant_id": tenant_id,
                "doc_id": doc_id,
                "chunk_id": chunk_id,
                "kb_id": kb_id or DEFAULT_KB_ID,
                "entity_uids": entity_uids,
            },
        )

    def upsert_doc_graph(
        self,
        tenant_id: str,
        doc_id: str,
        entities: list[EntityNode],
        edges: list[RelationEdge],
        chunk_links: dict[str, list[str]],
    ) -> None:
        """Idempotently replace a document's graph edges and chunk links without duplicating state."""
        self.delete_doc(tenant_id, doc_id)
        for node in entities:
            self.upsert_entity(node)
        for edge in edges:
            self.upsert_edge(edge)
        for chunk_id, eids in chunk_links.items():
            self.link_chunk_entities(tenant_id, doc_id, chunk_id, eids)

    def delete_doc(self, tenant_id: str, doc_id: str) -> None:
        self._run(
            """
            MATCH ()-[r {tenant_id: $tenant_id, doc_id: $doc_id}]->()
            DELETE r
            """,
            {"tenant_id": tenant_id, "doc_id": doc_id},
        )
        self._run(
            """
            MATCH (c:Chunk {tenant_id: $tenant_id, doc_id: $doc_id})
            DETACH DELETE c
            """,
            {"tenant_id": tenant_id, "doc_id": doc_id},
        )

    def delete_document(self, tenant_id: str, doc_id: str) -> None:
        self.delete_doc(tenant_id, doc_id)

    def delete_governance_edges(
        self,
        tenant_id: str,
        relations: set[str],
        doc_id_prefix: str = "__gov__:",
    ) -> None:
        valid_rels = sorted(r for r in relations if r in VALID_RELATION_TYPES)
        if not valid_rels:
            return
        rel_pattern = "|".join(valid_rels)
        self._run(
            f"""
            MATCH ()-[r:{rel_pattern} {{tenant_id: $tenant_id}}]->()
            WHERE r.doc_id STARTS WITH $prefix
            DELETE r
            """,
            {"tenant_id": tenant_id, "prefix": doc_id_prefix},
        )

    def resolve_entities(self, tenant_id: str, text: str) -> list[str]:
        if not text:
            return []
        rows = self._run(
            """
            MATCH (e:Entity {tenant_id: $tenant_id})
            RETURN e.entity_id AS entity_id, e.name AS name, coalesce(e.aliases, []) AS aliases
            """,
            {"tenant_id": tenant_id},
        )
        aliases_map: dict[str, set[str]] = defaultdict(set)
        for row in rows:
            eid = str(row.get("entity_id") or "").strip()
            if not eid:
                continue
            surfaces = [eid, str(row.get("name") or "").strip(), *(str(a) for a in (row.get("aliases") or []))]
            for surface in surfaces:
                norm = normalize_entity_key(surface)
                if len(norm) >= 2:
                    aliases_map[norm].add(eid)

        norm_text = normalize_entity_key(text)
        raw_low = text.lower()
        matched: list[str] = []
        seen: set[str] = set()
        for alias in sorted(aliases_map.keys(), key=len, reverse=True):
            if InMemoryGraphStore._alias_matches(alias, norm_text, raw_low):
                for eid in sorted(aliases_map[alias]):
                    if eid not in seen:
                        seen.add(eid)
                        matched.append(eid)
        return matched

    def expand_subgraph(
        self,
        tenant_id: str,
        seed_entity_ids: list[str],
        *,
        max_hops: int = 2,
        allowed_relations: set[str] | None = None,
    ) -> tuple[dict[str, float], dict[str, list[str]], dict[str, float], dict[str, list[str]]]:
        if not seed_entity_ids:
            return {}, {}, {}, {}

        allowed = allowed_relations or {"DEPENDS_ON", "REQUIRES", "BELONGS_TO", "CONFLICTS_WITH"}
        valid_rels = sorted(r for r in allowed if r in VALID_RELATION_TYPES)
        hops = max(1, min(int(max_hops), 3))

        adj: dict[str, list[tuple[str, str, float, bool]]] = defaultdict(list)
        if valid_rels:
            rel_pattern = "|".join(valid_rels)
            edge_rows = self._run(
                f"""
                MATCH (s:Entity {{tenant_id: $tenant_id}})
                WHERE s.entity_id IN $seeds
                MATCH p = (s)-[rs:{rel_pattern}*1..{hops}]-(t:Entity {{tenant_id: $tenant_id}})
                WHERE ALL(rel IN rs WHERE rel.tenant_id = $tenant_id)
                UNWIND relationships(p) AS r
                RETURN DISTINCT
                    startNode(r).entity_id AS src,
                    type(r) AS rel,
                    endNode(r).entity_id AS tgt,
                    coalesce(r.weight, 1.0) AS weight
                """,
                {"tenant_id": tenant_id, "seeds": list(seed_entity_ids)},
            )
            seen_edges: set[tuple[str, str, str]] = set()
            for row in edge_rows:
                src = str(row.get("src") or "")
                rel = str(row.get("rel") or "")
                tgt = str(row.get("tgt") or "")
                weight = float(row.get("weight", 1.0))
                if not src or not tgt or rel not in allowed:
                    continue
                if (src, rel, tgt) in seen_edges:
                    continue
                seen_edges.add((src, rel, tgt))
                adj[src].append((tgt, rel, weight, False))
                adj[tgt].append((src, rel, weight * 0.72, True))

        entity_scores: dict[str, float] = {}
        entity_paths: dict[str, list[str]] = defaultdict(list)

        queue: deque[tuple[str, int, float, str]] = deque()
        for eid in seed_entity_ids:
            entity_scores[eid] = 0.45
            entity_paths[eid].append(eid)
            queue.append((eid, 0, 1.0, eid))

        while queue:
            cur, hop, flow, path_str = queue.popleft()
            if hop >= max_hops:
                continue
            for nxt, rel, weight, is_rev in adj.get(cur, []):
                if nxt in seed_entity_ids:
                    continue
                hop_factor = 0.95 if hop == 0 else 0.82
                nxt_score = flow * weight * hop_factor
                arrow = f"<-{rel}-" if is_rev else f"-{rel}->"
                nxt_path = f"{path_str} {arrow} {nxt}"
                if nxt_score > entity_scores.get(nxt, 0.0) + 1e-9:
                    entity_scores[nxt] = nxt_score
                    if nxt_path not in entity_paths[nxt]:
                        entity_paths[nxt].append(nxt_path)
                    queue.append((nxt, hop + 1, nxt_score, nxt_path))
                elif nxt_path not in entity_paths[nxt] and len(entity_paths[nxt]) < 3:
                    entity_paths[nxt].append(nxt_path)

        # Fetch chunk links from Neo4j for all reached entities
        chunk_rows = self._run(
            """
            MATCH (c:Chunk {tenant_id: $tenant_id})-[:MENTIONS]->(e:Entity {tenant_id: $tenant_id})
            WHERE e.entity_id IN $eids
            RETURN e.entity_id AS entity_id, collect(DISTINCT c.chunk_id) AS chunk_ids
            """,
            {"tenant_id": tenant_id, "eids": list(entity_scores.keys())},
        )
        entity_chunks: dict[str, set[str]] = {}
        for row in chunk_rows:
            eid = str(row.get("entity_id") or "")
            cids = {str(cid) for cid in (row.get("chunk_ids") or []) if cid}
            if eid and cids:
                entity_chunks[eid] = cids

        chunk_scores: dict[str, float] = defaultdict(float)
        chunk_paths: dict[str, list[str]] = defaultdict(list)
        for eid, escore in entity_scores.items():
            linked = entity_chunks.get(eid)
            if not linked:
                continue
            specificity = 1.0 / (1.0 + 0.15 * max(0, len(linked) - 1))
            contrib = escore * specificity
            for cid in linked:
                chunk_scores[cid] += contrib
                for p in entity_paths.get(eid, []):
                    if p not in chunk_paths[cid] and len(chunk_paths[cid]) < 4:
                        chunk_paths[cid].append(p)

        return entity_scores, dict(entity_paths), dict(chunk_scores), dict(chunk_paths)

    def stats(
        self,
        tenant_id: str | None = None,
        *,
        allowed_doc_ids: set[str] | None = None,
    ) -> dict[str, int]:
        if allowed_doc_ids is not None:
            allowed_list = sorted(allowed_doc_ids)
            if not allowed_list:
                return {"entities": 0, "edges": 0, "chunk_entity_links": 0}
            params: dict[str, Any] = {"allowed_doc_ids": allowed_list}
            edge_where = (
                "WHERE type(r) <> 'MENTIONS' AND ("
                "r.doc_id IN $allowed_doc_ids OR "
                "(r.doc_id STARTS WITH '__gov__:' AND s.entity_id IN $allowed_doc_ids AND t.entity_id IN $allowed_doc_ids)"
                ")"
            )
            link_where = "WHERE c.doc_id IN $allowed_doc_ids"
            if tenant_id:
                params["tenant_id"] = tenant_id
                edge_where += " AND s.tenant_id = $tenant_id AND t.tenant_id = $tenant_id AND r.tenant_id = $tenant_id"
                link_where += " AND c.tenant_id = $tenant_id AND e.tenant_id = $tenant_id"
            edge_rows = self._run(
                f"""
                MATCH (s:Entity)-[r]->(t:Entity)
                {edge_where}
                RETURN count(r) AS cnt,
                       collect(DISTINCT s.entity_id) AS src_ids,
                       collect(DISTINCT t.entity_id) AS tgt_ids
                """,
                params,
            )
            link_rows = self._run(
                f"""
                MATCH (c:Chunk)-[r:MENTIONS]->(e:Entity)
                {link_where}
                RETURN count(r) AS cnt, collect(DISTINCT e.entity_id) AS ent_ids
                """,
                params,
            )
            ent_set: set[str] = set()
            edge_cnt = 0
            if edge_rows:
                edge_cnt = int(edge_rows[0].get("cnt") or 0)
                ent_set.update(str(x) for x in (edge_rows[0].get("src_ids") or []) if x)
                ent_set.update(str(x) for x in (edge_rows[0].get("tgt_ids") or []) if x)
            link_cnt = 0
            if link_rows:
                link_cnt = int(link_rows[0].get("cnt") or 0)
                ent_set.update(str(x) for x in (link_rows[0].get("ent_ids") or []) if x)
            return {
                "entities": len(ent_set),
                "edges": edge_cnt,
                "chunk_entity_links": link_cnt,
            }

        if tenant_id:
            ent_rows = self._run(
                "MATCH (e:Entity {tenant_id: $tenant_id}) RETURN count(e) AS cnt",
                {"tenant_id": tenant_id},
            )
            edge_rows = self._run(
                "MATCH (:Entity {tenant_id: $tenant_id})-[r {tenant_id: $tenant_id}]->(:Entity {tenant_id: $tenant_id}) WHERE type(r) <> 'MENTIONS' RETURN count(r) AS cnt",
                {"tenant_id": tenant_id},
            )
            link_rows = self._run(
                "MATCH (c:Chunk {tenant_id: $tenant_id})-[r:MENTIONS]->(:Entity {tenant_id: $tenant_id}) RETURN count(r) AS cnt",
                {"tenant_id": tenant_id},
            )
        else:
            ent_rows = self._run("MATCH (e:Entity) RETURN count(e) AS cnt")
            edge_rows = self._run(
                "MATCH (:Entity)-[r]->(:Entity) WHERE type(r) <> 'MENTIONS' RETURN count(r) AS cnt"
            )
            link_rows = self._run("MATCH (:Chunk)-[r:MENTIONS]->(:Entity) RETURN count(r) AS cnt")

        return {
            "entities": int(ent_rows[0]["cnt"]) if ent_rows else 0,
            "edges": int(edge_rows[0]["cnt"]) if edge_rows else 0,
            "chunk_entity_links": int(link_rows[0]["cnt"]) if link_rows else 0,
        }

    def preview_graph(
        self,
        tenant_id: str | None = None,
        *,
        limit_nodes: int = 50,
        limit_edges: int = 100,
        allowed_doc_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        if allowed_doc_ids is not None and not allowed_doc_ids:
            return {"nodes": [], "edges": []}

        params: dict[str, Any] = {"limit_nodes": int(limit_nodes), "limit_edges": int(limit_edges)}
        where_tenant = ""
        if tenant_id:
            where_tenant = "WHERE e.tenant_id = $tenant_id"
            params["tenant_id"] = tenant_id

        edge_where = "WHERE type(r) <> 'MENTIONS'"
        if tenant_id:
            edge_where += " AND r.tenant_id = $tenant_id"
        if allowed_doc_ids is not None:
            params["allowed_doc_ids"] = sorted(allowed_doc_ids)
            edge_where += (
                " AND (r.doc_id IN $allowed_doc_ids OR "
                "(r.doc_id STARTS WITH '__gov__:' AND s.entity_id IN $allowed_doc_ids AND t.entity_id IN $allowed_doc_ids))"
            )
        edges = self._run(
            f"""
            MATCH (s:Entity)-[r]->(t:Entity)
            {edge_where}
            RETURN s.entity_id AS source_id, type(r) AS relation, t.entity_id AS target_id,
                   r.doc_id AS doc_id, r.tenant_id AS tenant_id, coalesce(r.weight, 1.0) AS weight
            ORDER BY s.entity_id, type(r), t.entity_id
            LIMIT $limit_edges
            """,
            params,
        )

        endpoint_ids = sorted(
            {
                eid
                for e in edges
                for eid in (e.get("source_id"), e.get("target_id"))
                if eid
            }
        )
        endpoint_nodes: list[dict[str, Any]] = []
        if endpoint_ids:
            ep_params: dict[str, Any] = {"endpoint_ids": endpoint_ids}
            ep_where = "WHERE e.entity_id IN $endpoint_ids"
            if tenant_id:
                ep_where += " AND e.tenant_id = $tenant_id"
                ep_params["tenant_id"] = tenant_id
            endpoint_nodes = self._run(
                f"""
                MATCH (e:Entity)
                {ep_where}
                RETURN e.entity_id AS entity_id, e.name AS name, e.entity_type AS entity_type,
                       e.tenant_id AS tenant_id, coalesce(e.aliases, []) AS aliases
                ORDER BY e.entity_id
                """,
                ep_params,
            )

        if allowed_doc_ids is not None:
            chunk_where = "WHERE c.doc_id IN $allowed_doc_ids"
            if tenant_id:
                chunk_where += " AND c.tenant_id = $tenant_id AND e.tenant_id = $tenant_id"
            general_nodes = self._run(
                f"""
                MATCH (c:Chunk)-[:MENTIONS]->(e:Entity)
                {chunk_where}
                RETURN DISTINCT e.entity_id AS entity_id, e.name AS name, e.entity_type AS entity_type,
                       e.tenant_id AS tenant_id, coalesce(e.aliases, []) AS aliases
                ORDER BY e.entity_id
                LIMIT $limit_nodes
                """,
                params,
            )
        else:
            general_nodes = self._run(
                f"""
                MATCH (e:Entity)
                {where_tenant}
                RETURN e.entity_id AS entity_id, e.name AS name, e.entity_type AS entity_type,
                       e.tenant_id AS tenant_id, coalesce(e.aliases, []) AS aliases
                ORDER BY e.entity_id
                LIMIT $limit_nodes
                """,
                params,
            )

        merged_nodes: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for n in endpoint_nodes:
            key = (str(n.get("tenant_id") or ""), str(n.get("entity_id") or ""))
            if key not in seen:
                seen.add(key)
                merged_nodes.append(n)
        node_cap = max(int(limit_nodes), len(merged_nodes))
        for n in general_nodes:
            if len(merged_nodes) >= node_cap:
                break
            key = (str(n.get("tenant_id") or ""), str(n.get("entity_id") or ""))
            if key not in seen:
                seen.add(key)
                merged_nodes.append(n)

        return {"nodes": merged_nodes, "edges": edges}

    def backend_info(self) -> dict[str, Any]:
        status = "ok"
        try:
            verify = getattr(self._driver, "verify_connectivity", None)
            if callable(verify):
                verify()
        except Exception as exc:  # pragma: no cover
            status = f"degraded: {exc}"
        return {
            "backend": "neo4j",
            "status": status,
            "uri": self.uri,
            "user": self.user or "none",
        }

    def close(self) -> None:
        close_fn = getattr(self._driver, "close", None)
        if callable(close_fn):
            close_fn()
