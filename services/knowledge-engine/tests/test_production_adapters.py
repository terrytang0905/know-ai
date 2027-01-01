"""Unit and opt-in live tests for MilvusVectorStore, Neo4jGraphStore, backend factories, and /internal/overview."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import unittest
from typing import Any
from urllib import request as urlrequest

from know_ai.compiler.neo4j_store import Neo4jGraphStore
from know_ai.compiler.ontology import InMemoryGraphStore, OntologyGraphBuilder
from know_ai.compiler.parser import MarkdownStructureParser
from know_ai.engine import (
    KnowledgeEngine,
    create_graph_store_from_env,
    create_vector_store_from_env,
)
from know_ai.models import CompiledChunk, DocumentEnvelope, EntityNode, QueryRequest, RelationEdge
from know_ai.retrieval.milvus_store import MilvusVectorStore, build_milvus_filter
from know_ai.retrieval.vector import DeterministicDenseEmbedder, cosine_similarity
from know_ai.server import create_http_server


class _FakeSchema:
    def __init__(self) -> None:
        self.fields: list[dict[str, Any]] = []

    def add_field(self, **kwargs: Any) -> None:
        self.fields.append(kwargs)


class _FakeIndexParams:
    def __init__(self) -> None:
        self.indexes: list[dict[str, Any]] = []

    def add_index(self, **kwargs: Any) -> None:
        self.indexes.append(kwargs)


class FakeMilvusClient:
    """In-memory behavioral fake of pymilvus.MilvusClient evaluating Milvus filter expressions."""

    def __init__(self) -> None:
        self.collections: dict[str, dict[str, Any]] = {}
        self.rows: dict[str, dict[str, dict[str, Any]]] = {}
        self.loaded: set[str] = set()
        self.last_filter: str = ""
        self.closed = False

    def has_collection(self, collection_name: str) -> bool:
        return collection_name in self.collections

    def create_schema(self, **kwargs: Any) -> _FakeSchema:
        return _FakeSchema()

    def prepare_index_params(self) -> _FakeIndexParams:
        return _FakeIndexParams()

    def create_collection(
        self,
        *,
        collection_name: str,
        schema: _FakeSchema,
        index_params: _FakeIndexParams,
        consistency_level: str = "Strong",
    ) -> None:
        self.collections[collection_name] = {
            "schema": schema,
            "index_params": index_params,
            "consistency_level": consistency_level,
        }
        self.rows[collection_name] = {}

    def load_collection(self, collection_name: str) -> None:
        self.loaded.add(collection_name)

    def upsert(self, *, collection_name: str, data: list[dict[str, Any]]) -> dict[str, int]:
        col = self.rows[collection_name]
        for row in data:
            pk = row.get("chunk_id") or row.get("memory_id") or row.get("skill_uid") or row.get("skill_id")
            col[pk] = dict(row)
        return {"upsert_count": len(data)}

    @staticmethod
    def _matches_filter(row: dict[str, Any], expr: str) -> bool:
        if not expr or expr.strip() in {'chunk_id != ""', 'memory_id != ""', 'skill_uid != ""'}:
            return True
        for clause in expr.split(" and "):
            c = clause.strip()
            m_eq = re.match(r'^(\w+)\s*==\s*"(.*)"$', c)
            if m_eq:
                field, val = m_eq.group(1), m_eq.group(2).replace('\\"', '"').replace("\\\\", "\\")
                if str(row.get(field, "")) != val:
                    return False
                continue
            m_in = re.match(r"^(\w+)\s+in\s+\[(.*)\]$", c)
            if m_in:
                field = m_in.group(1)
                vals = [v.strip().strip('"') for v in m_in.group(2).split(",") if v.strip()]
                if str(row.get(field, "")) not in vals:
                    return False
                continue
            m_arr = re.match(r"^array_contains_any\((\w+),\s*\[(.*)\]\)$", c)
            if m_arr:
                field = m_arr.group(1)
                wanted = {v.strip().strip('"') for v in m_arr.group(2).split(",") if v.strip()}
                actual = set(row.get(field) or [])
                if not actual.intersection(wanted):
                    return False
                continue
        return True

    def delete(self, *, collection_name: str, filter: str = "") -> dict[str, int]:
        col = self.rows[collection_name]
        to_del = [cid for cid, row in col.items() if self._matches_filter(row, filter)]
        for cid in to_del:
            del col[cid]
        return {"delete_count": len(to_del)}

    def query(
        self,
        *,
        collection_name: str,
        filter: str = "",
        output_fields: list[str] | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        col = self.rows[collection_name]
        out = []
        for row in [col[k] for k in sorted(col.keys())]:
            if self._matches_filter(row, filter):
                if output_fields:
                    out.append({k: row.get(k) for k in output_fields})
                else:
                    out.append(dict(row))
        if offset:
            out = out[offset:]
        if limit is not None:
            out = out[:limit]
        return out

    def search(
        self,
        *,
        collection_name: str,
        data: list[list[float]],
        filter: str = "",
        limit: int = 10,
        output_fields: list[str] | None = None,
        search_params: dict[str, Any] | None = None,
    ) -> list[list[dict[str, Any]]]:
        self.last_filter = filter
        q_vec = data[0]
        col = self.rows[collection_name]
        hits: list[dict[str, Any]] = []
        for row in col.values():
            if not self._matches_filter(row, filter):
                continue
            sim = cosine_similarity(q_vec, row["vector"])
            ent = {k: row.get(k) for k in (output_fields or row.keys())}
            hits.append(
                {
                    "id": row.get("chunk_id") or row.get("memory_id") or row.get("skill_uid") or row.get("skill_id"),
                    "distance": sim,
                    "entity": ent,
                }
            )
        hits.sort(key=lambda h: (-h["distance"], h["id"]))
        return [hits[:limit]]

    def close(self) -> None:
        self.closed = True


class FakeNeo4jSession:
    """Minimal Cypher simulator backing FakeNeo4jDriver for offline unit tests."""

    def __init__(self, driver: "FakeNeo4jDriver") -> None:
        self.driver = driver

    def __enter__(self) -> "FakeNeo4jSession":
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def run(self, query: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        q = " ".join(query.split())
        self.driver.executed_queries.append(q)

        if q.startswith("CREATE CONSTRAINT") or q.startswith("CREATE INDEX"):
            self.driver.schema_statements.append(q)
            return []

        if "MERGE (s:Skill {uid: $uid})" in q:
            uid = params["uid"]
            self.driver.skills[uid] = {
                "uid": uid,
                "tenant_id": params["tenant_id"],
                "skill_id": params["skill_id"],
                "name": params["name"],
                "description": params["description"],
                "triggers": list(params["triggers"]),
                "tags": list(params["tags"]),
                "input_schema_json": params.get("input_schema_json", "{}"),
                "instructions": params["instructions"],
                "version": params["version"],
                "acl_scopes": list(params["acl_scopes"]),
                "status": params["status"],
                "content_hash": params["content_hash"],
                "created_at": params["created_at"],
                "updated_at": params["updated_at"],
                "metadata_json": params.get("metadata_json", "{}"),
            }
            return []

        if "MATCH (s:Skill {uid: $uid}) DETACH DELETE s" in q:
            self.driver.skills.pop(params["uid"], None)
            return []

        if "MATCH (s:Skill" in q:
            t = params.get("tenant_id")
            rows = [
                dict(s)
                for s in self.driver.skills.values()
                if t is None or s["tenant_id"] == t
            ]
            rows.sort(key=lambda r: (r["tenant_id"], r["skill_id"]))
            return rows

        if "MERGE (m:Memory {uid: $uid})" in q:
            uid = params["uid"]
            self.driver.memories[uid] = {
                "uid": uid,
                "memory_id": params["memory_id"],
                "tenant_id": params["tenant_id"],
                "user_id": params["user_id"],
                "agent_id": params["agent_id"],
                "session_id": params.get("session_id"),
                "memory_type": params["memory_type"],
                "memory_key": params.get("memory_key"),
                "content": params["content"],
                "summary": params["summary"],
                "content_hash": params["content_hash"],
                "importance": params["importance"],
                "ttl_seconds": params.get("ttl_seconds"),
                "expires_at": params.get("expires_at"),
                "status": params["status"],
                "superseded_by": params.get("superseded_by"),
                "created_at": params["created_at"],
                "updated_at": params["updated_at"],
                "metadata_json": params.get("metadata_json", "{}"),
            }
            return []

        if "MATCH (n:Memory {uid: $newer_uid})" in q:
            self.driver.memory_supersedes.add(
                (params["tenant_id"], params["user_id"], params["newer_uid"], params["older_uid"])
            )
            return []

        if "MATCH (m:Memory {uid: $uid}) DETACH DELETE m" in q:
            self.driver.memories.pop(params["uid"], None)
            return []

        if "MATCH (m:Memory)" in q:
            t = params.get("tenant_id")
            u = params.get("user_id")
            rows = [
                dict(m)
                for m in self.driver.memories.values()
                if (t is None or m["tenant_id"] == t) and (u is None or m["user_id"] == u)
            ]
            rows.sort(key=lambda r: (r["tenant_id"], r["user_id"], r["memory_id"]))
            return rows

        if "MERGE (k:KnowledgeBase {uid: $uid})" in q:
            uid = params["uid"]
            existing = self.driver.kbs.get(uid)
            if existing is None:
                self.driver.kbs[uid] = {
                    "uid": uid,
                    "tenant_id": params["tenant_id"],
                    "kb_id": params["kb_id"],
                    "name": params["name"],
                    "description": params["description"],
                    "default_acl_scopes": list(params["default_acl_scopes"]),
                    "source_tags": list(params["source_tags"]),
                    "created_at": params["created_at"],
                    "updated_at": params["updated_at"],
                    "status": params["status"],
                }
            else:
                existing["name"] = params["name"]
                existing["description"] = params["description"]
                existing["default_acl_scopes"] = list(params["default_acl_scopes"])
                existing["source_tags"] = list(params["source_tags"])
                existing["updated_at"] = params["updated_at"]
                existing["status"] = params["status"]
            return []

        if "MATCH (k:KnowledgeBase {uid: $uid}) DETACH DELETE k" in q:
            self.driver.kbs.pop(params["uid"], None)
            return []

        if "MATCH (k:KnowledgeBase" in q:
            t = params.get("tenant_id")
            rows = [
                {
                    "tenant_id": k["tenant_id"],
                    "kb_id": k["kb_id"],
                    "name": k["name"],
                    "description": k["description"],
                    "default_acl_scopes": list(k["default_acl_scopes"]),
                    "source_tags": list(k["source_tags"]),
                    "created_at": k["created_at"],
                    "updated_at": k["updated_at"],
                    "status": k["status"],
                }
                for k in self.driver.kbs.values()
                if t is None or k["tenant_id"] == t
            ]
            rows.sort(key=lambda r: (r["tenant_id"], r["kb_id"]))
            return rows

        if "MERGE (o:OntologyTerm {uid: $uid})" in q:
            uid = params["uid"]
            existing = self.driver.ontology_terms.get(uid)
            if existing is None:
                self.driver.ontology_terms[uid] = {
                    "uid": uid,
                    "tenant_id": params["tenant_id"],
                    "entity_id": params["entity_id"],
                    "name": params["name"],
                    "entity_type": params["entity_type"],
                    "aliases": list(params["aliases"]),
                }
            else:
                if params["entity_type"]:
                    existing["entity_type"] = params["entity_type"]
                existing["name"] = params["name"]
                existing["aliases"] = list(dict.fromkeys([*existing["aliases"], *params["aliases"]]))
            return []

        if "MATCH (o:OntologyTerm" in q:
            t = params.get("tenant_id")
            rows = [
                {
                    "tenant_id": o["tenant_id"],
                    "entity_id": o["entity_id"],
                    "name": o["name"],
                    "entity_type": o["entity_type"],
                    "aliases": list(o["aliases"]),
                }
                for o in self.driver.ontology_terms.values()
                if t is None or o["tenant_id"] == t
            ]
            rows.sort(key=lambda r: (r["tenant_id"], r["entity_id"]))
            return rows

        if "MERGE (e:Entity {uid: $uid})" in q:
            uid = params["uid"]
            existing = self.driver.entities.get(uid)
            if existing is None:
                self.driver.entities[uid] = {
                    "uid": uid,
                    "tenant_id": params["tenant_id"],
                    "entity_id": params["entity_id"],
                    "name": params["name"],
                    "entity_type": params["entity_type"],
                    "aliases": list(params["aliases"]),
                }
            else:
                if existing["entity_type"] == "Entity" and params["entity_type"]:
                    existing["entity_type"] = params["entity_type"]
                existing["name"] = params["name"]
                merged = list(dict.fromkeys([*existing["aliases"], *params["aliases"]]))
                existing["aliases"] = merged
            return []

        m_edge = re.search(r"MERGE \(s\)-\[r:([A-Z_]+) \{tenant_id: \$tenant_id, doc_id: \$doc_id\}\]->\(t\)", q)
        if m_edge:
            rel = m_edge.group(1)
            for uid_key, id_key in (("src_uid", "src_id"), ("tgt_uid", "tgt_id")):
                if params[uid_key] not in self.driver.entities:
                    self.driver.entities[params[uid_key]] = {
                        "uid": params[uid_key],
                        "tenant_id": params["tenant_id"],
                        "entity_id": params[id_key],
                        "name": params[id_key],
                        "entity_type": "Entity",
                        "aliases": [],
                    }
            key = (params["tenant_id"], params["src_id"], rel, params["tgt_id"], params["doc_id"])
            prev = self.driver.edges.get(key)
            w = max(prev["weight"], params["weight"]) if prev else params["weight"]
            self.driver.edges[key] = {
                "tenant_id": params["tenant_id"],
                "source_id": params["src_id"],
                "relation": rel,
                "target_id": params["tgt_id"],
                "doc_id": params["doc_id"],
                "weight": w,
            }
            return []

        if "MERGE (c:Chunk {uid: $cuid})" in q:
            cuid = params["cuid"]
            self.driver.chunks[cuid] = {
                "uid": cuid,
                "tenant_id": params["tenant_id"],
                "doc_id": params["doc_id"],
                "chunk_id": params["chunk_id"],
                "kb_id": params.get("kb_id", "default"),
            }
            self.driver.mentions[cuid] = {
                euid for euid in params["entity_uids"] if euid in self.driver.entities
            }
            return []

        if "MATCH ()-[r {tenant_id: $tenant_id, doc_id: $doc_id}]->() DELETE r" in q:
            to_del = [
                k for k, e in self.driver.edges.items()
                if e["tenant_id"] == params["tenant_id"] and e["doc_id"] == params["doc_id"]
            ]
            for k in to_del:
                del self.driver.edges[k]
            return []

        if "MATCH (c:Chunk {tenant_id: $tenant_id, doc_id: $doc_id}) DETACH DELETE c" in q:
            to_del = [
                cuid for cuid, c in self.driver.chunks.items()
                if c["tenant_id"] == params["tenant_id"] and c["doc_id"] == params["doc_id"]
            ]
            for cuid in to_del:
                del self.driver.chunks[cuid]
                self.driver.mentions.pop(cuid, None)
            return []

        if "WHERE r.doc_id STARTS WITH $prefix DELETE r" in q:
            m_rels = re.search(r"\[r:([A-Z_|]+) ", q)
            rel_set = set(m_rels.group(1).split("|")) if m_rels else set()
            to_del = [
                k for k, e in self.driver.edges.items()
                if e["tenant_id"] == params["tenant_id"]
                and e["relation"] in rel_set
                and e["doc_id"].startswith(params["prefix"])
            ]
            for k in to_del:
                del self.driver.edges[k]
            return []

        if "RETURN e.entity_id AS entity_id, e.name AS name, coalesce(e.aliases, []) AS aliases" in q:
            return [
                {"entity_id": e["entity_id"], "name": e["name"], "aliases": list(e["aliases"])}
                for e in self.driver.entities.values()
                if e["tenant_id"] == params["tenant_id"]
            ]

        if "UNWIND relationships(p) AS r" in q:
            m_rels = re.search(r"rs:([A-Z_|]+)\*1\.\.(\d+)", q)
            rel_set = set(m_rels.group(1).split("|")) if m_rels else set()
            max_hops = int(m_rels.group(2)) if m_rels else 2
            tenant = params["tenant_id"]
            frontier = set(params["seeds"])
            visited = set(frontier)
            matched_edges: list[dict[str, Any]] = []
            for _ in range(max_hops):
                nxt_frontier: set[str] = set()
                for e in self.driver.edges.values():
                    if e["tenant_id"] != tenant or e["relation"] not in rel_set:
                        continue
                    if e["source_id"] in frontier or e["target_id"] in frontier:
                        matched_edges.append(
                            {
                                "src": e["source_id"],
                                "rel": e["relation"],
                                "tgt": e["target_id"],
                                "weight": e["weight"],
                            }
                        )
                        if e["source_id"] not in visited:
                            nxt_frontier.add(e["source_id"])
                        if e["target_id"] not in visited:
                            nxt_frontier.add(e["target_id"])
                visited |= nxt_frontier
                frontier = nxt_frontier
            return matched_edges

        if "RETURN e.entity_id AS entity_id, collect(DISTINCT c.chunk_id) AS chunk_ids" in q:
            tenant = params["tenant_id"]
            eids = set(params["eids"])
            by_eid: dict[str, set[str]] = {}
            for cuid, euids in self.driver.mentions.items():
                ch = self.driver.chunks.get(cuid)
                if not ch or ch["tenant_id"] != tenant:
                    continue
                for euid in euids:
                    ent = self.driver.entities.get(euid)
                    if ent and ent["tenant_id"] == tenant and ent["entity_id"] in eids:
                        by_eid.setdefault(ent["entity_id"], set()).add(ch["chunk_id"])
            return [{"entity_id": eid, "chunk_ids": sorted(cids)} for eid, cids in by_eid.items()]

        if "RETURN count(e) AS cnt" in q:
            t = params.get("tenant_id")
            cnt = sum(1 for e in self.driver.entities.values() if t is None or e["tenant_id"] == t)
            return [{"cnt": cnt}]

        if "WHERE type(r) <> 'MENTIONS' RETURN count(r) AS cnt" in q:
            t = params.get("tenant_id")
            cnt = sum(1 for e in self.driver.edges.values() if t is None or e["tenant_id"] == t)
            return [{"cnt": cnt}]

        if "MATCH (c:Chunk" in q and "RETURN count(r) AS cnt" in q or "MATCH (:Chunk)-[r:MENTIONS]" in q:
            t = params.get("tenant_id")
            cnt = 0
            for cuid, euids in self.driver.mentions.items():
                ch = self.driver.chunks.get(cuid)
                if ch and (t is None or ch["tenant_id"] == t):
                    cnt += len(euids)
            return [{"cnt": cnt}]

        if "e.entity_id IN $endpoint_ids" in q:
            t = params.get("tenant_id")
            ep_ids = set(params.get("endpoint_ids") or [])
            nodes = [
                {
                    "entity_id": e["entity_id"],
                    "name": e["name"],
                    "entity_type": e["entity_type"],
                    "tenant_id": e["tenant_id"],
                    "aliases": list(e["aliases"]),
                }
                for e in self.driver.entities.values()
                if e["entity_id"] in ep_ids and (t is None or e["tenant_id"] == t)
            ]
            nodes.sort(key=lambda n: n["entity_id"])
            return nodes

        if "ORDER BY e.entity_id LIMIT $limit_nodes" in q:
            t = params.get("tenant_id")
            nodes = [
                {
                    "entity_id": e["entity_id"],
                    "name": e["name"],
                    "entity_type": e["entity_type"],
                    "tenant_id": e["tenant_id"],
                    "aliases": list(e["aliases"]),
                }
                for e in self.driver.entities.values()
                if t is None or e["tenant_id"] == t
            ]
            nodes.sort(key=lambda n: n["entity_id"])
            return nodes[: params["limit_nodes"]]

        if "ORDER BY s.entity_id, type(r), t.entity_id LIMIT $limit_edges" in q:
            t = params.get("tenant_id")
            edges = [dict(e) for e in self.driver.edges.values() if t is None or e["tenant_id"] == t]
            edges.sort(key=lambda e: (e["source_id"], e["relation"], e["target_id"]))
            return edges[: params["limit_edges"]]

        raise AssertionError(f"Unhandled Cypher in FakeNeo4jSession: {q}")


class FakeNeo4jDriver:
    def __init__(self) -> None:
        self.entities: dict[str, dict[str, Any]] = {}
        self.ontology_terms: dict[str, dict[str, Any]] = {}
        self.kbs: dict[str, dict[str, Any]] = {}
        self.memories: dict[str, dict[str, Any]] = {}
        self.memory_supersedes: set[tuple[str, str, str, str]] = set()
        self.skills: dict[str, dict[str, Any]] = {}
        self.edges: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
        self.chunks: dict[str, dict[str, Any]] = {}
        self.mentions: dict[str, set[str]] = {}
        self.schema_statements: list[str] = []
        self.executed_queries: list[str] = []
        self.closed = False

    def session(self, **kwargs: Any) -> FakeNeo4jSession:
        return FakeNeo4jSession(self)

    def verify_connectivity(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class ProductionAdapterTests(unittest.TestCase):
    def test_milvus_filter_expression_and_acl_lifecycle_idempotency(self) -> None:
        expr = build_milvus_filter(tenant_id="acme", acl_scopes=["engineering"], include_deprecated=False)
        self.assertIn('tenant_id == "acme"', expr)
        self.assertIn('lifecycle_status in ["active", "conflicted"]', expr)
        self.assertIn('array_contains_any(acl_scopes, ["__public__", "engineering", "public"])', expr)

        # Wildcard "*" must NEVER bypass ACL filtering in Milvus
        expr_wild = build_milvus_filter(tenant_id="acme", acl_scopes=["*"], include_deprecated=True)
        self.assertIn('array_contains_any(acl_scopes, ["__public__"])', expr_wild)
        self.assertNotIn("lifecycle_status", expr_wild)

        fake_client = FakeMilvusClient()
        embedder = DeterministicDenseEmbedder(dim=128)
        store = MilvusVectorStore(
            uri="http://fake:19530",
            collection_name="test_chunks",
            embedder=embedder,
            metric_type="COSINE",
            client=fake_client,
        )

        # Verify schema includes all required fields and matching embedder dim
        fields = {f["field_name"]: f for f in fake_client.collections["test_chunks"]["schema"].fields}
        for name in ("chunk_id", "vector", "doc_id", "tenant_id", "acl_scopes", "lifecycle_status", "version", "section_path", "text", "metadata"):
            self.assertIn(name, fields)
        self.assertEqual(fields["vector"]["dim"], 128)

        c1 = CompiledChunk(
            chunk_id="doc-a::000",
            doc_id="doc-a",
            doc_family="doc-a",
            tenant_id="acme",
            acl_scopes=["engineering"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            content_hash="h1",
            section_path="Retention",
            chunk_type="text",
            text="Audit logs retained 365 days.",
            lifecycle_status="active",
        )
        c2 = CompiledChunk(
            chunk_id="doc-a::001",
            doc_id="doc-a",
            doc_family="doc-a",
            tenant_id="acme",
            acl_scopes=["engineering"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            content_hash="h1",
            section_path="Extra",
            chunk_type="text",
            text="Secondary chunk to be replaced.",
            lifecycle_status="active",
        )
        c_secret = CompiledChunk(
            chunk_id="doc-sec::000",
            doc_id="doc-sec",
            doc_family="doc-sec",
            tenant_id="acme",
            acl_scopes=["exec-confidential"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            content_hash="h2",
            section_path="M&A",
            chunk_type="text",
            text="Project Horizon acquisition price is $145M.",
            lifecycle_status="active",
        )
        c_dep = CompiledChunk(
            chunk_id="doc-old::000",
            doc_id="doc-old",
            doc_family="doc-a",
            tenant_id="acme",
            acl_scopes=["engineering"],
            version="v0.9",
            effective_at="2024-01-01T00:00:00Z",
            content_hash="h0",
            section_path="Legacy",
            chunk_type="text",
            text="Audit logs retained 90 days.",
            lifecycle_status="deprecated",
        )

        store.upsert_chunks([c1, c2, c_secret, c_dep])
        self.assertEqual(store.count_chunks(tenant_id="acme"), 4)

        # Idempotent re-upsert with fewer chunks replaces prior chunks for doc-a with 0 duplicates
        store.upsert_chunks([c1])
        self.assertEqual(store.count_chunks(tenant_id="acme", doc_id="doc-a"), 1)
        self.assertEqual(store.count_chunks(tenant_id="acme"), 3)

        # Unauthorized ACL query cannot see exec-confidential chunk
        hits_eng = store.search(
            "Project Horizon acquisition price",
            tenant_id="acme",
            acl_scopes=["engineering"],
            include_deprecated=False,
        )
        self.assertNotIn("doc-sec", [ch.doc_id for ch, _ in hits_eng])

        # Authorized ACL query finds exec-confidential chunk
        hits_exec = store.search(
            "Project Horizon acquisition price",
            tenant_id="acme",
            acl_scopes=["exec-confidential"],
            include_deprecated=False,
        )
        self.assertIn("doc-sec", [ch.doc_id for ch, _ in hits_exec])

        # Deprecated chunk excluded by default, returned when include_deprecated=True
        hits_active = store.search("Audit logs retained", tenant_id="acme", acl_scopes=["engineering"], include_deprecated=False)
        self.assertNotIn("doc-old", [ch.doc_id for ch, _ in hits_active])
        hits_all = store.search("Audit logs retained", tenant_id="acme", acl_scopes=["engineering"], include_deprecated=True)
        self.assertIn("doc-old", [ch.doc_id for ch, _ in hits_all])

        # Delete removes doc completely
        store.delete_doc("acme", "doc-sec")
        self.assertEqual(store.count_chunks(tenant_id="acme", doc_id="doc-sec"), 0)
        store.close()
        self.assertTrue(fake_client.closed)

    def test_neo4j_adapter_parity_with_inmemory_graph_store(self) -> None:
        fake_driver = FakeNeo4jDriver()
        neo_store = Neo4jGraphStore(uri="bolt://fake:7687", user="neo4j", password="dev", driver=fake_driver)
        mem_store = InMemoryGraphStore()

        self.assertEqual(len(fake_driver.schema_statements), 12)

        terms = [
            {"entity_id": "OrderGateway", "name": "OrderGateway", "entity_type": "Service", "aliases": ["OGW", "订单网关"]},
            {"entity_id": "TokenVault", "name": "TokenVault", "entity_type": "Service", "aliases": ["TVS"]},
            {"entity_id": "HSMCluster", "name": "HSMCluster", "entity_type": "Component", "aliases": ["HSM"]},
        ]
        parser = MarkdownStructureParser()
        docs = [
            DocumentEnvelope(
                doc_id="d1",
                doc_family="d1",
                source="test",
                tenant_id="t1",
                acl_scopes=["eng"],
                version="v1.0",
                effective_at="2026-01-01T00:00:00Z",
                raw_content="# OGW\nDepends-On: TokenVault\nHandles orders.",
                metadata={"primary_entity": "OrderGateway"},
            ),
            DocumentEnvelope(
                doc_id="d2",
                doc_family="d2",
                source="test",
                tenant_id="t1",
                acl_scopes=["eng"],
                version="v1.0",
                effective_at="2026-01-01T00:00:00Z",
                raw_content="# TVS\nRequires: HSMCluster\nSeals keys.",
                metadata={"primary_entity": "TokenVault"},
            ),
            DocumentEnvelope(
                doc_id="d3",
                doc_family="d3",
                source="test",
                tenant_id="t1",
                acl_scopes=["eng"],
                version="v1.0",
                effective_at="2026-01-01T00:00:00Z",
                raw_content="# HSM\nHardware quorum 3-of-5.",
                metadata={"primary_entity": "HSMCluster"},
            ),
        ]

        for store in (mem_store, neo_store):
            builder = OntologyGraphBuilder(store)
            builder.register_ontology_terms("t1", terms)
            for doc in docs:
                builder.index_document(doc, parser.compile_document(doc))

        # Re-indexing same document via upsert_doc_graph must not duplicate edges or chunk links
        before_stats = neo_store.stats(tenant_id="t1")
        neo_store.upsert_doc_graph(
            "t1",
            "d1",
            [EntityNode(entity_id="OrderGateway", name="OrderGateway", entity_type="Service", aliases=["OGW"], tenant_id="t1")],
            [RelationEdge(source_id="OrderGateway", relation="DEPENDS_ON", target_id="TokenVault", doc_id="d1", tenant_id="t1")],
            {"t1::d1::000": ["OrderGateway", "TokenVault"]},
        )
        self.assertEqual(neo_store.stats(tenant_id="t1")["edges"], before_stats["edges"])

        # Alias resolution parity (including Chinese alias)
        self.assertEqual(
            neo_store.resolve_entities("t1", "订单网关 outage"),
            mem_store.resolve_entities("t1", "订单网关 outage"),
        )

        # 2-hop subgraph expansion parity
        neo_ent, neo_paths, neo_chunks, _ = neo_store.expand_subgraph("t1", ["OrderGateway"], max_hops=2)
        mem_ent, _, mem_chunks, _ = mem_store.expand_subgraph("t1", ["OrderGateway"], max_hops=2)
        self.assertEqual(set(neo_ent.keys()), set(mem_ent.keys()))
        self.assertIn("HSMCluster", neo_ent)
        self.assertTrue(any("HSMCluster" in p for p in neo_paths["HSMCluster"]))
        self.assertEqual(set(neo_chunks.keys()), set(mem_chunks.keys()))

        # Delete removes bridge edges and chunk links
        neo_store.delete_doc("t1", "d2")
        neo_after, _, _, _ = neo_store.expand_subgraph("t1", ["OrderGateway"], max_hops=2)
        self.assertNotIn("HSMCluster", neo_after)

        # Reject invalid relation
        with self.assertRaises(ValueError):
            neo_store.upsert_edge(RelationEdge("OrderGateway", "INVALID_REL", "TokenVault", "d1", "t1"))

        neo_store.close()
        self.assertTrue(fake_driver.closed)

    def test_engine_governance_syncs_lifecycle_updates_to_milvus_and_exposes_overview(self) -> None:
        fake_milvus = FakeMilvusClient()
        fake_neo4j = FakeNeo4jDriver()
        embedder = DeterministicDenseEmbedder()
        vstore = MilvusVectorStore(uri="http://fake:19530", collection_name="gov_test", embedder=embedder, client=fake_milvus)
        gstore = Neo4jGraphStore(uri="bolt://fake:7687", driver=fake_neo4j)
        eng = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore,
            graph_store=gstore,
            reference_time="2026-06-01T00:00:00Z",
        )

        v1 = DocumentEnvelope(
            doc_id="pol-ret-v1",
            doc_family="pol-ret",
            source="policy",
            tenant_id="acme",
            acl_scopes=["engineering"],
            version="v1.0",
            effective_at="2024-01-01T00:00:00Z",
            raw_content="# Retention\nAudit logs must be retained for 180 days.",
        )
        v2 = DocumentEnvelope(
            doc_id="pol-ret-v2",
            doc_family="pol-ret",
            source="policy",
            tenant_id="acme",
            acl_scopes=["engineering"],
            version="v2.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# Retention\nAudit logs must be retained for 365 days.",
        )
        eng.compile_upsert(v1)
        eng.compile_upsert(v2)

        # Verify Milvus record for v1 was updated to deprecated when v2 arrived
        v1_rows = fake_milvus.query(collection_name="gov_test", filter='doc_id == "pol-ret-v1"')
        self.assertEqual(len(v1_rows), 1)
        self.assertEqual(v1_rows[0]["lifecycle_status"], "deprecated")

        resp = eng.query(QueryRequest(query="How many days must audit logs be retained?", tenant_id="acme", acl_scopes=["engineering"]))
        self.assertFalse(resp.abstained)
        self.assertIn("pol-ret-v2", [c.doc_id for c in resp.citations])
        self.assertNotIn("pol-ret-v1", [c["doc_id"] for c in resp.retrieved_chunks])

        # Verify HTTP /healthz and /internal/overview
        server = create_http_server(eng, host="127.0.0.1", port=0)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            with urlrequest.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5.0) as r:
                health = json.loads(r.read().decode("utf-8"))
            self.assertEqual(health["backends"]["vector_store"]["backend"], "milvus")
            self.assertEqual(health["backends"]["graph_store"]["backend"], "neo4j")

            with urlrequest.urlopen(f"http://127.0.0.1:{port}/internal/overview?tenant_id=acme", timeout=5.0) as r:
                ov = json.loads(r.read().decode("utf-8"))
            self.assertEqual(ov["corpus"]["documents"], 2)
            self.assertEqual(ov["lifecycle_counts"]["active"], 1)
            self.assertEqual(ov["lifecycle_counts"]["deprecated"], 1)
            self.assertGreaterEqual(len(ov["graph"]["nodes"]), 2)
        finally:
            server.shutdown()
            server.server_close()
            th.join(timeout=2.0)
            eng.close()

    def test_overview_prioritizes_edge_endpoint_nodes_for_supersedes_and_conflicts(self) -> None:
        from know_ai.compiler.ontology import InMemoryGraphStore

        for backend_name in ("memory", "neo4j"):
            with self.subTest(backend=backend_name):
                if backend_name == "memory":
                    gstore = InMemoryGraphStore()
                    eng = KnowledgeEngine(graph_store=gstore, reference_time="2026-06-01T00:00:00Z")
                else:
                    fake_milvus = FakeMilvusClient()
                    fake_neo4j = FakeNeo4jDriver()
                    embedder = DeterministicDenseEmbedder()
                    vstore = MilvusVectorStore(
                        uri="http://fake:19530",
                        collection_name="overview_ep_test",
                        embedder=embedder,
                        client=fake_milvus,
                    )
                    gstore = Neo4jGraphStore(uri="bolt://fake:7687", driver=fake_neo4j)
                    eng = KnowledgeEngine(
                        embedder=embedder,
                        vector_store=vstore,
                        graph_store=gstore,
                        reference_time="2026-06-01T00:00:00Z",
                    )

                try:
                    # Insert 55 alphabetically-earlier entities ("Entity_00".."Entity_54") that sort before lowercase "pol-..."
                    for i in range(55):
                        gstore.upsert_entity(
                            EntityNode(
                                entity_id=f"Entity_{i:02d}",
                                name=f"Entity {i:02d}",
                                entity_type="Service",
                                aliases=[],
                                tenant_id="acme",
                            )
                        )
                    # Add SUPERSEDES and CONFLICTS_WITH endpoints that sort AFTER Entity_54
                    for doc_eid in (
                        "pol-data-retention-v1",
                        "pol-data-retention-v2",
                        "pol-vendor-access-ops",
                        "pol-vendor-access-sec",
                    ):
                        gstore.upsert_entity(
                            EntityNode(
                                entity_id=doc_eid,
                                name=doc_eid,
                                entity_type="Document",
                                aliases=[],
                                tenant_id="acme",
                            )
                        )
                    gstore.upsert_edge(
                        RelationEdge(
                            source_id="pol-data-retention-v2",
                            relation="SUPERSEDES",
                            target_id="pol-data-retention-v1",
                            doc_id="pol-data-retention-v2",
                            tenant_id="acme",
                        )
                    )
                    gstore.upsert_edge(
                        RelationEdge(
                            source_id="pol-vendor-access-ops",
                            relation="CONFLICTS_WITH",
                            target_id="pol-vendor-access-sec",
                            doc_id="pol-vendor-access-ops",
                            tenant_id="acme",
                        )
                    )

                    ov = eng.overview(tenant_id="acme")
                    node_ids = {n["entity_id"] for n in ov["graph"]["nodes"]}
                    edges = ov["graph"]["edges"]
                    relations = {e["relation"] for e in edges}
                    self.assertIn("SUPERSEDES", relations)
                    self.assertIn("CONFLICTS_WITH", relations)
                    for edge in edges:
                        self.assertIn(edge["source_id"], node_ids)
                        self.assertIn(edge["target_id"], node_ids)
                finally:
                    eng.close()

    def test_backend_factories_env_validation(self) -> None:
        prev = {k: os.environ.get(k) for k in ("VECTOR_STORE_BACKEND", "GRAPH_STORE_BACKEND")}
        try:
            os.environ.pop("VECTOR_STORE_BACKEND", None)
            os.environ.pop("GRAPH_STORE_BACKEND", None)
            self.assertEqual(create_vector_store_from_env().backend_info()["backend"], "memory")
            self.assertEqual(create_graph_store_from_env().backend_info()["backend"], "memory")

            os.environ["VECTOR_STORE_BACKEND"] = "invalid_vec"
            with self.assertRaises(ValueError):
                create_vector_store_from_env()

            os.environ["VECTOR_STORE_BACKEND"] = "memory"
            os.environ["GRAPH_STORE_BACKEND"] = "invalid_graph"
            with self.assertRaises(ValueError):
                create_graph_store_from_env()
        finally:
            for k, v in prev.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


@unittest.skipUnless(os.environ.get("KNOWAI_LIVE_INFRA") == "1", "Set KNOWAI_LIVE_INFRA=1 to run live Milvus & Neo4j tests")
class LiveInfraAdapterTests(unittest.TestCase):
    def test_live_milvus_and_neo4j_roundtrip(self) -> None:
        suffix = str(int(time.time() * 1000))
        tenant = f"live-test-{suffix}"
        milvus_uri = os.environ.get("MILVUS_URI", "http://127.0.0.1:19530")
        neo4j_uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
        neo4j_user = os.environ.get("NEO4J_USER", "neo4j")
        neo4j_password = os.environ.get("NEO4J_PASSWORD", "knowai_dev_password")

        vstore = MilvusVectorStore(uri=milvus_uri, collection_name=f"knowai_live_{suffix}")
        gstore = Neo4jGraphStore(uri=neo4j_uri, user=neo4j_user, password=neo4j_password)
        eng = KnowledgeEngine(vector_store=vstore, graph_store=gstore, reference_time="2026-06-01T00:00:00Z")
        try:
            doc = DocumentEnvelope(
                doc_id="live-doc-1",
                doc_family="live-doc-1",
                source="live-test",
                tenant_id=tenant,
                acl_scopes=["engineering"],
                version="v1.0",
                effective_at="2026-01-01T00:00:00Z",
                raw_content="# LiveService\nDepends-On: LiveDB\nError code `ERR_LIVE_200` confirms live Milvus and Neo4j.",
                metadata={"primary_entity": "LiveService"},
            )
            r1 = eng.compile_upsert(doc)
            self.assertEqual(r1["status"], "upserted")
            self.assertEqual(vstore.count_chunks(tenant_id=tenant, doc_id="live-doc-1"), 1)
            self.assertGreaterEqual(gstore.stats(tenant_id=tenant)["edges"], 1)

            resp = eng.query(QueryRequest(query="What does ERR_LIVE_200 confirm?", tenant_id=tenant, acl_scopes=["engineering"]))
            self.assertFalse(resp.abstained)
            self.assertIn("live-doc-1", [c.doc_id for c in resp.citations])

            eng.delete_document("live-doc-1", tenant_id=tenant)
            self.assertEqual(vstore.count_chunks(tenant_id=tenant, doc_id="live-doc-1"), 0)
            self.assertEqual(gstore.stats(tenant_id=tenant)["chunk_entity_links"], 0)
        finally:
            try:
                vstore._client.drop_collection(f"knowai_live_{suffix}")
            except Exception:
                pass
            eng.close()


if __name__ == "__main__":
    unittest.main()
