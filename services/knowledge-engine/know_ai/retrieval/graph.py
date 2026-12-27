"""Graph retriever: query entity/alias resolution -> 1-2 hop expansion -> chunk retrieval."""

from __future__ import annotations

from typing import Callable

from know_ai.compiler.ontology import GraphStore
from know_ai.models import CompiledChunk
from know_ai.text import tokenize


class GraphRetriever:
    """Retrieves chunks reachable through 1-2 hop ontology & dependency subgraphs."""

    def __init__(self, graph_store: GraphStore, max_hops: int = 2) -> None:
        self.graph_store = graph_store
        self.max_hops = max_hops

    def search(
        self,
        query: str,
        tenant_id: str,
        chunks_by_id: dict[str, CompiledChunk],
        *,
        top_k: int = 10,
        include_deprecated: bool = False,
        predicate: Callable[[CompiledChunk], bool] | None = None,
    ) -> list[tuple[CompiledChunk, float, list[str]]]:
        seeds = self.graph_store.resolve_entities(tenant_id, query)
        if not seeds:
            return []

        allowed = {"DEPENDS_ON", "REQUIRES", "BELONGS_TO", "CONFLICTS_WITH"}
        if include_deprecated:
            allowed.add("SUPERSEDES")

        entity_scores, _, chunk_scores, chunk_paths = self.graph_store.expand_subgraph(
            tenant_id,
            seeds,
            max_hops=self.max_hops,
            allowed_relations=allowed,
        )
        if not chunk_scores:
            return []

        q_tokens = set(tokenize(query))
        seed_set = set(seeds)
        discovered_neighbors = {eid for eid in entity_scores if eid not in seed_set}
        scored: list[tuple[CompiledChunk, float, list[str]]] = []

        for cid, base_score in chunk_scores.items():
            ch = chunks_by_id.get(cid)
            if ch is None:
                continue
            if predicate is not None and not predicate(ch):
                continue

            paths = chunk_paths.get(cid, [])
            ch_tokens = set(tokenize(f"{ch.section_path} {ch.text}"))
            overlap = len(q_tokens & ch_tokens) / max(1, len(q_tokens))
            has_multi_hop = any("->" in p or "<-" in p for p in paths)
            primary_ent = str(ch.metadata.get("primary_entity") or "")
            is_neighbor_owner = primary_ent in discovered_neighbors
            # Prefer dedicated documents of discovered 1-2 hop neighbors over passing mentions
            owner_mult = 1.45 if is_neighbor_owner else (0.85 if primary_ent in seed_set else 0.70)
            hop_bonus = 0.30 if has_multi_hop else 0.0
            final_score = base_score * owner_mult * (1.0 + 0.90 * overlap + hop_bonus)
            scored.append((ch, final_score, paths))

        scored.sort(key=lambda item: (-item[1], item[0].chunk_id))
        return scored[:top_k]
