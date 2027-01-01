"""Lightweight Ontology & Knowledge Graph Builder with pluggable GraphStore."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import defaultdict, deque
import re
import threading
from typing import Any

from know_ai.models import (
    CompiledChunk,
    DEFAULT_KB_ID,
    DocumentEnvelope,
    EntityNode,
    KnowledgeBase,
    RelationEdge,
    VALID_RELATION_TYPES,
)
from know_ai.text import extract_code_identifiers, normalize_entity_key

_DIRECTIVE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("DEPENDS_ON", re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:Depends[- ]On|依赖)\s*[:：]\s*(.+)$")),
    ("REQUIRES", re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:Requires|前置要求|需要)\s*[:：]\s*(.+)$")),
    ("BELONGS_TO", re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:Belongs[- ]To|Owner|Team|归属|负责团队)\s*[:：]\s*(.+)$")),
    ("SUPERSEDES", re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:Supersedes|替代|取代)\s*[:：]\s*(.+)$")),
    ("CONFLICTS_WITH", re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:Conflicts[- ]With|冲突)\s*[:：]\s*(.+)$")),
]

_BACKTICK_ENTITY_RE = re.compile(r"`([A-Za-z][A-Za-z0-9_.:/-]{2,40})`")


class GraphStore(ABC):
    """Abstract Graph Store interface (Phase 1: in-memory; Phase 2: Neo4j)."""

    @abstractmethod
    def upsert_entity(self, node: EntityNode) -> None:
        ...

    @abstractmethod
    def upsert_edge(self, edge: RelationEdge) -> None:
        ...

    @abstractmethod
    def link_chunk_entities(
        self,
        tenant_id: str,
        doc_id: str,
        chunk_id: str,
        entity_ids: list[str],
        kb_id: str = DEFAULT_KB_ID,
    ) -> None:
        ...

    @abstractmethod
    def delete_document(self, tenant_id: str, doc_id: str) -> None:
        ...

    def delete_doc(self, tenant_id: str, doc_id: str) -> None:
        self.delete_document(tenant_id, doc_id)

    def delete_governance_edges(
        self,
        tenant_id: str,
        relations: set[str],
        doc_id_prefix: str = "__gov__:",
    ) -> None:
        return None

    def upsert_doc_graph(
        self,
        tenant_id: str,
        doc_id: str,
        entities: list[EntityNode],
        edges: list[RelationEdge],
        chunk_links: dict[str, list[str]],
    ) -> None:
        self.delete_document(tenant_id, doc_id)
        for node in entities:
            self.upsert_entity(node)
        for edge in edges:
            self.upsert_edge(edge)
        for chunk_id, eids in chunk_links.items():
            self.link_chunk_entities(tenant_id, doc_id, chunk_id, eids)

    @abstractmethod
    def resolve_entities(self, tenant_id: str, text: str) -> list[str]:
        ...

    @abstractmethod
    def expand_subgraph(
        self,
        tenant_id: str,
        seed_entity_ids: list[str],
        *,
        max_hops: int = 2,
        allowed_relations: set[str] | None = None,
    ) -> tuple[dict[str, float], dict[str, list[str]], dict[str, float], dict[str, list[str]]]:
        ...

    @abstractmethod
    def stats(
        self,
        tenant_id: str | None = None,
        *,
        allowed_doc_ids: set[str] | None = None,
    ) -> dict[str, int]:
        ...

    def preview_graph(
        self,
        tenant_id: str | None = None,
        *,
        limit_nodes: int = 50,
        limit_edges: int = 100,
        allowed_doc_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        return {"nodes": [], "edges": []}

    def upsert_ontology_terms(self, tenant_id: str, terms: list[dict[str, Any]]) -> None:
        for item in terms:
            name = str(item["name"]).strip()
            eid = str(item.get("entity_id") or name).strip()
            etype = str(item.get("entity_type") or "Entity").strip()
            aliases = [str(a).strip() for a in (item.get("aliases") or []) if str(a).strip()]
            self.upsert_entity(
                EntityNode(
                    entity_id=eid,
                    name=name,
                    entity_type=etype,
                    aliases=aliases,
                    tenant_id=tenant_id,
                )
            )

    def load_ontology_terms(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        """Load persisted ontology terms/aliases for cold-restart hydration."""
        return []

    def upsert_kb(self, kb: KnowledgeBase) -> None:
        """Persist a tenant-scoped KnowledgeBase space."""
        return None

    def delete_kb(self, tenant_id: str, kb_id: str) -> None:
        """Remove a persisted KnowledgeBase space."""
        return None

    def list_kbs(self, tenant_id: str | None = None) -> list[KnowledgeBase]:
        """Load persisted KnowledgeBase spaces for cold-restart hydration."""
        return []

    def upsert_memory(self, item: dict[str, Any]) -> None:
        """Persist a tenant+user-scoped :Memory node."""
        return None

    def link_memory_supersedes(self, tenant_id: str, user_id: str, newer_memory_id: str, older_memory_id: str) -> None:
        """Link (:Memory)-[:SUPERSEDES]->(:Memory) lineage."""
        return None

    def delete_memory(self, tenant_id: str, user_id: str, memory_id: str) -> None:
        """Delete a persisted :Memory node."""
        return None

    def list_memories(self, tenant_id: str | None = None, user_id: str | None = None) -> list[dict[str, Any]]:
        """Load persisted :Memory nodes for cold-restart hydration."""
        return []

    def upsert_skill(self, item: dict[str, Any]) -> None:
        """Persist a tenant-scoped :Skill node."""
        return None

    def delete_skill(self, tenant_id: str, skill_id: str) -> None:
        """Delete a persisted :Skill node."""
        return None

    def list_skills(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        """Load persisted :Skill nodes for cold-restart hydration."""
        return []

    def backend_info(self) -> dict[str, Any]:
        return {"backend": "memory", "status": "ok"}

    def close(self) -> None:
        return None


def _edge_is_allowed_for_docs(
    doc_id: str,
    source_id: str,
    target_id: str,
    allowed_doc_ids: set[str] | None,
) -> bool:
    if allowed_doc_ids is None:
        return True
    if not allowed_doc_ids:
        return False
    if doc_id.startswith("__gov__:"):
        return source_id in allowed_doc_ids and target_id in allowed_doc_ids
    return doc_id in allowed_doc_ids


class InMemoryGraphStore(GraphStore):
    """Deterministic in-memory graph store supporting 1-2 hop traversal and alias resolution."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        # (tenant_id, entity_id) -> EntityNode
        self._nodes: dict[tuple[str, str], EntityNode] = {}
        # tenant_id -> alias_key -> set[entity_id]
        self._alias_index: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        # tenant_id -> list[RelationEdge]
        self._edges: dict[str, list[RelationEdge]] = defaultdict(list)
        # (tenant_id, entity_id) -> set[chunk_id]
        self._entity_chunks: dict[tuple[str, str], set[str]] = defaultdict(set)
        # (tenant_id, doc_id) -> set[chunk_id]
        self._doc_chunks: dict[tuple[str, str], set[str]] = defaultdict(set)
        # (tenant_id, entity_id) -> normalized ontology term dict
        self._ontology_terms: dict[tuple[str, str], dict[str, Any]] = {}
        # (tenant_id, kb_id) -> KnowledgeBase
        self._kbs: dict[tuple[str, str], KnowledgeBase] = {}
        # (tenant_id, user_id, memory_id) -> memory dict
        self._memories: dict[tuple[str, str, str], dict[str, Any]] = {}
        # list of (tenant_id, user_id, newer_id, older_id)
        self._memory_supersedes: set[tuple[str, str, str, str]] = set()
        # (tenant_id, skill_id) -> skill dict
        self._skills: dict[tuple[str, str], dict[str, Any]] = {}

    def upsert_skill(self, item: dict[str, Any]) -> None:
        tid = str(item.get("tenant_id") or "").strip()
        sid = str(item.get("skill_id") or "").strip()
        if tid and sid:
            self._skills[(tid, sid)] = dict(item)

    def delete_skill(self, tenant_id: str, skill_id: str) -> None:
        self._skills.pop((tenant_id, skill_id), None)

    def list_skills(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for (tid, _), item in sorted(self._skills.items()):
            if tenant_id is not None and tid != tenant_id:
                continue
            out.append(dict(item))
        return out

    def upsert_memory(self, item: dict[str, Any]) -> None:
        tid = str(item.get("tenant_id") or "").strip()
        uid = str(item.get("user_id") or "").strip()
        mid = str(item.get("memory_id") or "").strip()
        if tid and uid and mid:
            self._memories[(tid, uid, mid)] = dict(item)

    def link_memory_supersedes(self, tenant_id: str, user_id: str, newer_memory_id: str, older_memory_id: str) -> None:
        if tenant_id and user_id and newer_memory_id and older_memory_id:
            self._memory_supersedes.add((tenant_id, user_id, newer_memory_id, older_memory_id))

    def delete_memory(self, tenant_id: str, user_id: str, memory_id: str) -> None:
        self._memories.pop((tenant_id, user_id, memory_id), None)
        self._memory_supersedes = {
            edge
            for edge in self._memory_supersedes
            if not (
                edge[0] == tenant_id
                and edge[1] == user_id
                and (edge[2] == memory_id or edge[3] == memory_id)
            )
        }

    def list_memories(self, tenant_id: str | None = None, user_id: str | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for (tid, uid, _), item in sorted(self._memories.items()):
            if tenant_id is not None and tid != tenant_id:
                continue
            if user_id is not None and uid != user_id:
                continue
            out.append(dict(item))
        return out

    def upsert_kb(self, kb: KnowledgeBase) -> None:
        self._kbs[(kb.tenant_id, kb.kb_id)] = KnowledgeBase.from_dict(kb.to_dict())

    def delete_kb(self, tenant_id: str, kb_id: str) -> None:
        self._kbs.pop((tenant_id, kb_id), None)

    def list_kbs(self, tenant_id: str | None = None) -> list[KnowledgeBase]:
        out: list[KnowledgeBase] = []
        for (t_id, _), kb in sorted(self._kbs.items()):
            if tenant_id is not None and t_id != tenant_id:
                continue
            out.append(KnowledgeBase.from_dict(kb.to_dict()))
        return out

    def upsert_ontology_terms(self, tenant_id: str, terms: list[dict[str, Any]]) -> None:
        for item in terms:
            name = str(item["name"]).strip()
            eid = str(item.get("entity_id") or name).strip()
            etype = str(item.get("entity_type") or "Entity").strip()
            aliases = sorted({str(a).strip() for a in (item.get("aliases") or []) if str(a).strip()})
            key = (tenant_id, eid)
            existing = self._ontology_terms.get(key)
            if existing:
                merged_aliases = sorted(set(existing.get("aliases") or []) | set(aliases))
                existing["name"] = name
                existing["entity_type"] = etype or existing.get("entity_type") or "Entity"
                existing["aliases"] = merged_aliases
            else:
                self._ontology_terms[key] = {
                    "tenant_id": tenant_id,
                    "entity_id": eid,
                    "name": name,
                    "entity_type": etype,
                    "aliases": aliases,
                }
            self.upsert_entity(
                EntityNode(
                    entity_id=eid,
                    name=name,
                    entity_type=etype,
                    aliases=aliases,
                    tenant_id=tenant_id,
                )
            )

    def load_ontology_terms(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for (t_id, _), term in sorted(self._ontology_terms.items()):
            if tenant_id is not None and t_id != tenant_id:
                continue
            out.append(
                {
                    "tenant_id": term["tenant_id"],
                    "entity_id": term["entity_id"],
                    "name": term["name"],
                    "entity_type": term["entity_type"],
                    "aliases": list(term["aliases"]),
                }
            )
        return out

    def upsert_entity(self, node: EntityNode) -> None:
        with self._lock:
            key = (node.tenant_id, node.entity_id)
            existing = self._nodes.get(key)
            if existing:
                merged_aliases = sorted(set(existing.aliases) | set(node.aliases))
                existing.aliases = merged_aliases
                if node.entity_type and existing.entity_type == "Entity":
                    existing.entity_type = node.entity_type
                target = existing
            else:
                target = EntityNode(
                    entity_id=node.entity_id,
                    name=node.name,
                    entity_type=node.entity_type,
                    aliases=sorted(set(node.aliases)),
                    tenant_id=node.tenant_id,
                )
                self._nodes[key] = target

            for surface in [target.entity_id, target.name, *target.aliases]:
                norm = normalize_entity_key(surface)
                if len(norm) >= 2:
                    self._alias_index[target.tenant_id][norm].add(target.entity_id)

    def upsert_edge(self, edge: RelationEdge) -> None:
        if edge.relation not in VALID_RELATION_TYPES:
            raise ValueError(f"Unsupported relation type: {edge.relation}")
        with self._lock:
            edges = self._edges[edge.tenant_id]
            for existing in edges:
                if (
                    existing.source_id == edge.source_id
                    and existing.relation == edge.relation
                    and existing.target_id == edge.target_id
                    and existing.doc_id == edge.doc_id
                ):
                    existing.weight = max(existing.weight, edge.weight)
                    return
            edges.append(edge)

    def link_chunk_entities(
        self,
        tenant_id: str,
        doc_id: str,
        chunk_id: str,
        entity_ids: list[str],
        kb_id: str = DEFAULT_KB_ID,
    ) -> None:
        with self._lock:
            self._doc_chunks[(tenant_id, doc_id)].add(chunk_id)
            for eid in entity_ids:
                self._entity_chunks[(tenant_id, eid)].add(chunk_id)

    def delete_document(self, tenant_id: str, doc_id: str) -> None:
        with self._lock:
            # Remove edges attributed to doc_id
            self._edges[tenant_id] = [e for e in self._edges[tenant_id] if e.doc_id != doc_id]
            # Remove chunk links for doc_id
            chunk_ids = self._doc_chunks.pop((tenant_id, doc_id), set())
            if chunk_ids:
                for (t_id, eid), linked in list(self._entity_chunks.items()):
                    if t_id == tenant_id:
                        linked.difference_update(chunk_ids)

    def delete_governance_edges(self, tenant_id: str, relations: set[str], doc_id_prefix: str = "__gov__:") -> None:
        with self._lock:
            self._edges[tenant_id] = [
                e
                for e in self._edges[tenant_id]
                if not (e.relation in relations and e.doc_id.startswith(doc_id_prefix))
            ]

    def get_edges(self, tenant_id: str, relation: str | None = None) -> list[RelationEdge]:
        edges = self._edges.get(tenant_id, [])
        if relation is None:
            return list(edges)
        return [e for e in edges if e.relation == relation]

    def resolve_entities(self, tenant_id: str, text: str) -> list[str]:
        if not text:
            return []
        norm_text = normalize_entity_key(text)
        raw_low = text.lower()
        with self._lock:
            aliases_snapshot = {
                alias: sorted(eids)
                for alias, eids in self._alias_index.get(tenant_id, {}).items()
            }
        matched: list[str] = []
        seen: set[str] = set()

        # Check longer aliases first so specific names win before substrings
        for alias in sorted(aliases_snapshot.keys(), key=len, reverse=True):
            if self._alias_matches(alias, norm_text, raw_low):
                for eid in aliases_snapshot[alias]:
                    if eid not in seen:
                        seen.add(eid)
                        matched.append(eid)
        return matched

    @staticmethod
    def _alias_matches(alias: str, norm_text: str, raw_low: str) -> bool:
        # CJK alias: substring match is appropriate
        if any("\u4e00" <= ch <= "\u9fff" for ch in alias):
            return alias in norm_text or alias in raw_low
        # Short ASCII aliases require word boundaries to prevent false positives
        if len(alias) <= 3:
            return bool(re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", norm_text))
        return bool(
            re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", norm_text)
            or re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", raw_low)
        )

    def expand_subgraph(
        self,
        tenant_id: str,
        seed_entity_ids: list[str],
        *,
        max_hops: int = 2,
        allowed_relations: set[str] | None = None,
    ) -> tuple[dict[str, float], dict[str, list[str]], dict[str, float], dict[str, list[str]]]:
        """BFS 1-2 hop expansion over typed relations."""
        if not seed_entity_ids:
            return {}, {}, {}, {}

        allowed = allowed_relations or {"DEPENDS_ON", "REQUIRES", "BELONGS_TO", "CONFLICTS_WITH"}

        # Build adjacency (directed + attenuated reverse edges for discovery)
        adj: dict[str, list[tuple[str, str, float, bool]]] = defaultdict(list)
        with self._lock:
            tenant_edges = list(self._edges.get(tenant_id, []))
        for edge in tenant_edges:
            if edge.relation not in allowed:
                continue
            adj[edge.source_id].append((edge.target_id, edge.relation, edge.weight, False))
            adj[edge.target_id].append((edge.source_id, edge.relation, edge.weight * 0.72, True))

        entity_scores: dict[str, float] = {}
        entity_paths: dict[str, list[str]] = defaultdict(list)

        queue: deque[tuple[str, int, float, str]] = deque()
        for eid in seed_entity_ids:
            # Seed entities (hop 0) receive moderate weight because BM25/Vector already
            # retrieve direct lexical/semantic matches; Graph retrieval prioritizes 1-2 hop neighbors.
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

        # Map scored entities to linked chunks with entity specificity weighting
        chunk_scores: dict[str, float] = defaultdict(float)
        chunk_paths: dict[str, list[str]] = defaultdict(list)

        with self._lock:
            entity_chunks_snap = {
                eid: set(self._entity_chunks.get((tenant_id, eid), set()))
                for eid in entity_scores
            }
        for eid, escore in entity_scores.items():
            linked = entity_chunks_snap.get(eid, set())
            if not linked:
                continue
            # Specificity factor dampens ultra-generic entities linked to everything
            specificity = 1.0 / (1.0 + 0.15 * max(0, len(linked) - 1))
            # Give a modest boost to multi-hop discovered entities when traversing chains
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
        with self._lock:
            if allowed_doc_ids is not None:
                if not allowed_doc_ids:
                    return {"entities": 0, "edges": 0, "chunk_entity_links": 0}
                allowed_chunk_ids: set[str] = set()
                for (t_id, d_id), cids in self._doc_chunks.items():
                    if tenant_id is not None and t_id != tenant_id:
                        continue
                    if d_id in allowed_doc_ids:
                        allowed_chunk_ids.update(cids)

                edge_count = 0
                allowed_entities: set[tuple[str, str]] = set()
                for t_id, t_edges in self._edges.items():
                    if tenant_id is not None and t_id != tenant_id:
                        continue
                    for e in t_edges:
                        if _edge_is_allowed_for_docs(e.doc_id, e.source_id, e.target_id, allowed_doc_ids):
                            edge_count += 1
                            allowed_entities.add((t_id, e.source_id))
                            allowed_entities.add((t_id, e.target_id))

                link_count = 0
                for (t_id, eid), cids in self._entity_chunks.items():
                    if tenant_id is not None and t_id != tenant_id:
                        continue
                    matched_chunks = cids & allowed_chunk_ids
                    if matched_chunks:
                        link_count += len(matched_chunks)
                        allowed_entities.add((t_id, eid))

                return {
                    "entities": len(allowed_entities),
                    "edges": edge_count,
                    "chunk_entity_links": link_count,
                }

            if tenant_id:
                ent_count = sum(1 for (t_id, _) in self._nodes if t_id == tenant_id)
                edge_count = len(self._edges.get(tenant_id, []))
                link_count = sum(len(v) for (t_id, _), v in self._entity_chunks.items() if t_id == tenant_id)
                return {
                    "entities": ent_count,
                    "edges": edge_count,
                    "chunk_entity_links": link_count,
                }
            total_edges = sum(len(v) for v in self._edges.values())
            total_links = sum(len(v) for v in self._entity_chunks.values())
            return {
                "entities": len(self._nodes),
                "edges": total_edges,
                "chunk_entity_links": total_links,
            }

    def preview_graph(
        self,
        tenant_id: str | None = None,
        *,
        limit_nodes: int = 50,
        limit_edges: int = 100,
        allowed_doc_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if allowed_doc_ids is not None and not allowed_doc_ids:
                return {"nodes": [], "edges": []}

            edges: list[dict[str, Any]] = []
            for t_id, t_edges in sorted(self._edges.items()):
                if tenant_id is not None and t_id != tenant_id:
                    continue
                for e in t_edges:
                    if not _edge_is_allowed_for_docs(e.doc_id, e.source_id, e.target_id, allowed_doc_ids):
                        continue
                    edges.append(
                        {
                            "source_id": e.source_id,
                            "relation": e.relation,
                            "target_id": e.target_id,
                            "doc_id": e.doc_id,
                            "tenant_id": e.tenant_id,
                            "weight": e.weight,
                        }
                    )
            edges.sort(key=lambda item: (item["source_id"], item["relation"], item["target_id"]))
            selected_edges = edges[:limit_edges]

            endpoint_keys: set[tuple[str, str]] = set()
            for e in selected_edges:
                endpoint_keys.add((e["tenant_id"], e["source_id"]))
                endpoint_keys.add((e["tenant_id"], e["target_id"]))

            allowed_entity_keys: set[tuple[str, str]] | None = None
            if allowed_doc_ids is not None:
                allowed_chunk_ids: set[str] = set()
                for (t_id, d_id), cids in self._doc_chunks.items():
                    if tenant_id is not None and t_id != tenant_id:
                        continue
                    if d_id in allowed_doc_ids:
                        allowed_chunk_ids.update(cids)
                allowed_entity_keys = set(endpoint_keys)
                for (t_id, eid), cids in self._entity_chunks.items():
                    if tenant_id is not None and t_id != tenant_id:
                        continue
                    if cids & allowed_chunk_ids:
                        allowed_entity_keys.add((t_id, eid))

            endpoint_nodes: list[dict[str, Any]] = []
            other_nodes: list[dict[str, Any]] = []
            for (t_id, eid), n in sorted(self._nodes.items()):
                if tenant_id is not None and t_id != tenant_id:
                    continue
                if allowed_entity_keys is not None and (t_id, eid) not in allowed_entity_keys:
                    continue
                node_dict = {
                    "entity_id": n.entity_id,
                    "name": n.name,
                    "entity_type": n.entity_type,
                    "tenant_id": n.tenant_id,
                    "aliases": list(n.aliases),
                }
                if (t_id, eid) in endpoint_keys:
                    endpoint_nodes.append(node_dict)
                else:
                    other_nodes.append(node_dict)

            remaining = max(0, int(limit_nodes) - len(endpoint_nodes))
            nodes = endpoint_nodes + other_nodes[:remaining]
            return {"nodes": nodes, "edges": selected_edges}

    def backend_info(self) -> dict[str, Any]:
        st = self.stats()
        return {
            "backend": "memory",
            "status": "ok",
            "entities": st["entities"],
            "edges": st["edges"],
        }


class OntologyGraphBuilder:
    """Extracts domain entities, aliases, and typed relations into a GraphStore."""

    def __init__(self, store: GraphStore) -> None:
        self.store = store

    def register_ontology_terms(self, tenant_id: str, terms: list[dict[str, Any]]) -> None:
        self.store.upsert_ontology_terms(tenant_id, terms)

    def index_document(self, envelope: DocumentEnvelope, chunks: list[CompiledChunk]) -> list[str]:
        """Idempotently extract document-level & chunk-level entities and typed relations."""
        tenant_id = envelope.tenant_id
        doc_id = envelope.doc_id
        meta = envelope.metadata or {}

        # Remove stale edges/chunk links for this (tenant_id, doc_id) before writing updated state
        self.store.delete_document(tenant_id, doc_id)

        # 1. Register primary document entity & declared entities/aliases from metadata
        primary_entity = str(meta.get("primary_entity") or doc_id).strip()
        primary_type = str(meta.get("entity_type") or "Document").strip()
        primary_aliases = [str(a).strip() for a in (meta.get("aliases") or []) if str(a).strip()]
        if doc_id not in primary_aliases and primary_entity != doc_id:
            primary_aliases.append(doc_id)

        self.store.upsert_entity(
            EntityNode(
                entity_id=primary_entity,
                name=primary_entity,
                entity_type=primary_type,
                aliases=primary_aliases,
                tenant_id=tenant_id,
            )
        )

        doc_entities: set[str] = {primary_entity}

        for ent in meta.get("entities") or []:
            if isinstance(ent, str):
                eid = ent.strip()
                if eid:
                    self.store.upsert_entity(
                        EntityNode(entity_id=eid, name=eid, entity_type="Entity", tenant_id=tenant_id)
                    )
                    doc_entities.add(eid)
            elif isinstance(ent, dict) and ent.get("name"):
                name = str(ent["name"]).strip()
                eid = str(ent.get("entity_id") or name).strip()
                etype = str(ent.get("entity_type") or "Entity").strip()
                aliases = [str(a).strip() for a in (ent.get("aliases") or []) if str(a).strip()]
                self.store.upsert_entity(
                    EntityNode(entity_id=eid, name=name, entity_type=etype, aliases=aliases, tenant_id=tenant_id)
                )
                doc_entities.add(eid)

        # 2. Extract structured relations from metadata
        for rel_spec in meta.get("relations") or []:
            if not isinstance(rel_spec, dict):
                continue
            src = str(rel_spec.get("source") or primary_entity).strip()
            rel = str(rel_spec.get("relation") or "").strip().upper()
            tgt = str(rel_spec.get("target") or "").strip()
            if src and tgt and rel in VALID_RELATION_TYPES:
                self._ensure_entity(tenant_id, src)
                self._ensure_entity(tenant_id, tgt)
                self.store.upsert_edge(
                    RelationEdge(
                        source_id=src,
                        relation=rel,
                        target_id=tgt,
                        doc_id=doc_id,
                        tenant_id=tenant_id,
                        weight=float(rel_spec.get("weight", 1.0)),
                    )
                )
                doc_entities.add(src)
                doc_entities.add(tgt)

        # Shorthand metadata lists: depends_on, requires, belongs_to, supersedes, conflicts_with
        shorthand_map = {
            "depends_on": "DEPENDS_ON",
            "requires": "REQUIRES",
            "belongs_to": "BELONGS_TO",
            "supersedes": "SUPERSEDES",
            "conflicts_with": "CONFLICTS_WITH",
        }
        for key, rel_type in shorthand_map.items():
            targets = meta.get(key)
            if isinstance(targets, str):
                targets = [targets]
            for tgt in targets or []:
                tgt_clean = str(tgt).strip()
                if tgt_clean:
                    self._ensure_entity(tenant_id, tgt_clean)
                    self.store.upsert_edge(
                        RelationEdge(
                            source_id=primary_entity,
                            relation=rel_type,
                            target_id=tgt_clean,
                            doc_id=doc_id,
                            tenant_id=tenant_id,
                        )
                    )
                    doc_entities.add(tgt_clean)

        # 3. Extract inline Markdown relation directives & technical code entities
        for rel_type, regex in _DIRECTIVE_PATTERNS:
            for m in regex.finditer(envelope.raw_content):
                raw_targets = m.group(1)
                for part in re.split(r"[,，;；/]+", raw_targets):
                    cleaned = part.strip().strip("`* ")
                    if 2 <= len(cleaned) <= 64:
                        self._ensure_entity(tenant_id, cleaned)
                        self.store.upsert_edge(
                            RelationEdge(
                                source_id=primary_entity,
                                relation=rel_type,
                                target_id=cleaned,
                                doc_id=doc_id,
                                tenant_id=tenant_id,
                            )
                        )
                        doc_entities.add(cleaned)

        # Extract code identifiers (error codes, policy IDs) as ErrorCode/Identifier entities
        for code in extract_code_identifiers(envelope.raw_content):
            canon = code.upper()
            self.store.upsert_entity(
                EntityNode(
                    entity_id=canon,
                    name=canon,
                    entity_type="Identifier",
                    aliases=[code],
                    tenant_id=tenant_id,
                )
            )

        # 4. Link each chunk to entities mentioned in its text/section (plus primary entity)
        for chunk in chunks:
            haystack = f"{chunk.section_path}\n{chunk.text}"
            resolved = self.store.resolve_entities(tenant_id, haystack)
            chunk_ents = list(dict.fromkeys([primary_entity, *resolved]))
            # Also capture backticked service/component tokens mentioned directly in the chunk
            for bt in _BACKTICK_ENTITY_RE.findall(chunk.text):
                if bt in doc_entities and bt not in chunk_ents:
                    chunk_ents.append(bt)
            chunk.entities = chunk_ents
            self.store.link_chunk_entities(
                tenant_id,
                doc_id,
                chunk.chunk_id,
                chunk_ents,
                kb_id=chunk.kb_id,
            )

        return sorted(doc_entities)

    def _ensure_entity(self, tenant_id: str, name: str) -> None:
        self.store.upsert_entity(
            EntityNode(entity_id=name, name=name, entity_type="Entity", tenant_id=tenant_id)
        )
