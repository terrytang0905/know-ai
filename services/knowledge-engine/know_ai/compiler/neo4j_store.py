"""Production Neo4j GraphStore adapter backed by the official neo4j Python driver."""

from __future__ import annotations

from collections import defaultdict, deque
import os
import sys
import time
from typing import Any

from know_ai.compiler.ontology import GraphStore, InMemoryGraphStore
from know_ai.models import EntityNode, RelationEdge, VALID_RELATION_TYPES
from know_ai.text import normalize_entity_key


def _entity_uid(tenant_id: str, entity_id: str) -> str:
    return f"{tenant_id}::{entity_id}"


def _chunk_uid(tenant_id: str, chunk_id: str) -> str:
    return f"{tenant_id}::{chunk_id}"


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
            "CREATE INDEX knowai_entity_tenant_idx IF NOT EXISTS FOR (e:Entity) ON (e.tenant_id, e.entity_id)",
            "CREATE INDEX knowai_chunk_doc_idx IF NOT EXISTS FOR (c:Chunk) ON (c.tenant_id, c.doc_id)",
            "CREATE INDEX knowai_ontology_term_tenant_idx IF NOT EXISTS FOR (o:OntologyTerm) ON (o.tenant_id, o.entity_id)",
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

    def link_chunk_entities(self, tenant_id: str, doc_id: str, chunk_id: str, entity_ids: list[str]) -> None:
        cuid = _chunk_uid(tenant_id, chunk_id)
        entity_uids = [_entity_uid(tenant_id, eid) for eid in dict.fromkeys(entity_ids) if eid]
        self._run(
            """
            MERGE (c:Chunk {uid: $cuid})
            SET c.tenant_id = $tenant_id, c.doc_id = $doc_id, c.chunk_id = $chunk_id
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

    def stats(self, tenant_id: str | None = None) -> dict[str, int]:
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
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit_nodes": int(limit_nodes), "limit_edges": int(limit_edges)}
        where_tenant = ""
        if tenant_id:
            where_tenant = "WHERE e.tenant_id = $tenant_id"
            params["tenant_id"] = tenant_id

        nodes = self._run(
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
        edge_where = "WHERE type(r) <> 'MENTIONS'"
        if tenant_id:
            edge_where += " AND r.tenant_id = $tenant_id"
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
        return {"nodes": nodes, "edges": edges}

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
