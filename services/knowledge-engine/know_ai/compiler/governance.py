"""Version governance (active/deprecated/expired) and policy conflict detection."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import re
from typing import Iterable

from know_ai.compiler.ontology import GraphStore
from know_ai.models import CompiledChunk, DocumentEnvelope, EntityNode, RelationEdge, is_expired_at, parse_iso_dt

_VERSION_NUMS_RE = re.compile(r"\d+")
_DURATION_POLICY_RE = re.compile(
    r"(?i)\b(\d+)\s*(days?|hours?|minutes?|mins?|months?|years?|天|小时|分钟|个月|年)\b"
)
_NUMERIC_THRESHOLD_RE = re.compile(r"(?i)(?:must|shall|required|至少|不超过|必须|保留|轮换|retention|rotation|timeout)[^.\n。]{0,40}?(\d+\s*(?:days?|hours?|minutes?|months?|years?|%|ms|天|小时|分钟|个月|年))")


def parse_version_tuple(version: str) -> tuple[int, ...]:
    """Parse version string like 'v2.1.3' or '2.0' into a comparable integer tuple."""
    nums = [int(n) for n in _VERSION_NUMS_RE.findall(version or "")]
    if not nums:
        return (0,)
    # Pad to 3 components for consistent comparison (v2 == v2.0 == v2.0.0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _parse_iso_dt(value: str | None) -> datetime | None:
    return parse_iso_dt(value)


def _extract_policy_signature(envelope: DocumentEnvelope) -> str | None:
    """Extract a canonical policy directive value for conflict comparison."""
    meta = envelope.metadata or {}
    if meta.get("policy_value") is not None:
        return str(meta["policy_value"]).strip().lower()
    m = _NUMERIC_THRESHOLD_RE.search(envelope.raw_content)
    if m:
        return re.sub(r"\s+", " ", m.group(1).strip().lower())
    m2 = _DURATION_POLICY_RE.search(envelope.raw_content)
    if m2:
        return f"{m2.group(1)} {m2.group(2).lower().rstrip('s')}"
    return None


class VersionGovernanceEngine:
    """Tracks document families, marks superseded versions deprecated, and detects conflicts."""

    def __init__(
        self,
        graph_store: GraphStore | None = None,
        reference_time: str | None = None,
    ) -> None:
        self.graph_store = graph_store
        self.reference_time = _parse_iso_dt(reference_time)
        self._docs: dict[tuple[str, str], DocumentEnvelope] = {}
        self._chunks_by_doc: dict[tuple[str, str], list[CompiledChunk]] = {}

    def current_reference_time(self) -> datetime:
        """Return configured fixed clock (demo/eval) or live UTC wall-clock time."""
        return self.reference_time or datetime.now(timezone.utc)

    def _resolve_doc_key(self, doc_id: str, tenant_id: str | None = None) -> tuple[str, str] | None:
        if tenant_id is not None:
            key = (tenant_id, doc_id)
            return key if key in self._chunks_by_doc or key in self._docs else None
        matches = [key for key in self._docs if key[1] == doc_id]
        if len(matches) == 1:
            return matches[0]
        chunk_matches = [key for key in self._chunks_by_doc if key[1] == doc_id]
        if len(chunk_matches) == 1:
            return chunk_matches[0]
        return None

    def register_document(self, envelope: DocumentEnvelope, chunks: list[CompiledChunk]) -> None:
        key = (envelope.tenant_id, envelope.doc_id)
        self._docs[key] = envelope
        self._chunks_by_doc[key] = chunks
        self.recompute_tenant(envelope.tenant_id)

    def remove_document(self, doc_id: str, tenant_id: str | None = None) -> str | None:
        key = self._resolve_doc_key(doc_id, tenant_id=tenant_id)
        if key is None:
            return None
        doc = self._docs.pop(key, None)
        self._chunks_by_doc.pop(key, None)
        if doc is None:
            return None
        self.recompute_tenant(doc.tenant_id)
        return doc.tenant_id

    def get_document_status(self, doc_id: str, tenant_id: str | None = None) -> str | None:
        key = self._resolve_doc_key(doc_id, tenant_id=tenant_id)
        if key is None:
            return None
        chunks = self._chunks_by_doc.get(key)
        doc = self._docs.get(key)
        base_status = chunks[0].lifecycle_status if chunks else None
        if base_status is None:
            return None
        if base_status in {"active", "conflicted"} and doc is not None:
            if is_expired_at(doc.expires_at, self.current_reference_time()):
                return "expired"
        return base_status

    def get_conflicts(self, doc_id: str, tenant_id: str | None = None) -> list[str]:
        key = self._resolve_doc_key(doc_id, tenant_id=tenant_id)
        if key is None:
            return []
        chunks = self._chunks_by_doc.get(key)
        if not chunks:
            return []
        return list(chunks[0].conflict_doc_ids)

    def compute_tenant_governance(
        self,
        tenant_id: str,
        candidate_docs: dict[tuple[str, str], DocumentEnvelope] | None = None,
    ) -> tuple[dict[str, str], dict[str, list[str]], list[RelationEdge]]:
        """Purely compute lifecycle statuses, conflicts, and governance edges without mutating stores."""
        now = self.current_reference_time()
        docs_source = candidate_docs if candidate_docs is not None else self._docs
        tenant_docs = [d for (tid, _), d in docs_source.items() if tid == tenant_id]

        status_by_doc: dict[str, str] = {}
        conflicts_by_doc: dict[str, set[str]] = defaultdict(set)
        gov_edges: list[RelationEdge] = []

        # 1. Group by doc_family to resolve active vs deprecated vs expired
        by_family: dict[str, list[DocumentEnvelope]] = defaultdict(list)
        for doc in tenant_docs:
            by_family[doc.doc_family].append(doc)

        active_docs: dict[str, DocumentEnvelope] = {}

        for family, docs in by_family.items():
            non_expired: list[DocumentEnvelope] = []
            for doc in docs:
                if is_expired_at(doc.expires_at, now):
                    status_by_doc[doc.doc_id] = "expired"
                else:
                    non_expired.append(doc)

            if not non_expired:
                continue

            # Highest (version_tuple, effective_at, doc_id) wins as active
            non_expired.sort(
                key=lambda d: (
                    parse_version_tuple(d.version),
                    d.effective_at or "",
                    d.doc_id,
                ),
                reverse=True,
            )
            winner = non_expired[0]
            status_by_doc[winner.doc_id] = "active"
            active_docs[winner.doc_id] = winner

            for older in non_expired[1:]:
                status_by_doc[older.doc_id] = "deprecated"
                gov_edges.append(
                    RelationEdge(
                        source_id=winner.doc_id,
                        relation="SUPERSEDES",
                        target_id=older.doc_id,
                        doc_id=f"__gov__:{winner.doc_id}:SUPERSEDES:{older.doc_id}",
                        tenant_id=tenant_id,
                        weight=1.0,
                    )
                )

        # 2. Detect conflicts among active documents
        # (a) Explicit conflicts_with declarations in metadata
        for doc_id, doc in active_docs.items():
            declared = doc.metadata.get("conflicts_with")
            if isinstance(declared, str):
                declared = [declared]
            for other_id in declared or []:
                other_id = str(other_id).strip()
                if other_id in active_docs and other_id != doc_id:
                    conflicts_by_doc[doc_id].add(other_id)
                    conflicts_by_doc[other_id].add(doc_id)

        # (b) Contradictory active policies sharing the same policy_topic across different families
        by_topic: dict[str, list[DocumentEnvelope]] = defaultdict(list)
        for doc in active_docs.values():
            topic = str(doc.metadata.get("policy_topic") or "").strip().lower()
            if topic:
                by_topic[topic].append(doc)

        for topic, topic_docs in by_topic.items():
            if len(topic_docs) < 2:
                continue
            sigs = {d.doc_id: _extract_policy_signature(d) for d in topic_docs}
            for i in range(len(topic_docs)):
                for j in range(i + 1, len(topic_docs)):
                    d1, d2 = topic_docs[i], topic_docs[j]
                    if d1.doc_family == d2.doc_family:
                        continue
                    s1, s2 = sigs[d1.doc_id], sigs[d2.doc_id]
                    if s1 and s2 and s1 != s2:
                        conflicts_by_doc[d1.doc_id].add(d2.doc_id)
                        conflicts_by_doc[d2.doc_id].add(d1.doc_id)

        final_conflicts: dict[str, list[str]] = {}
        for doc in tenant_docs:
            did = doc.doc_id
            conflict_ids = sorted(conflicts_by_doc.get(did, set()))
            final_status = status_by_doc.get(did, "active")
            if conflict_ids and final_status == "active":
                final_status = "conflicted"
                for other_id in conflict_ids:
                    if did < other_id:
                        gov_edges.append(
                            RelationEdge(
                                source_id=did,
                                relation="CONFLICTS_WITH",
                                target_id=other_id,
                                doc_id=f"__gov__:{did}:CONFLICTS_WITH:{other_id}",
                                tenant_id=tenant_id,
                                weight=1.0,
                            )
                        )
            status_by_doc[did] = final_status
            final_conflicts[did] = conflict_ids

        return status_by_doc, final_conflicts, gov_edges

    def apply_governance_edges(self, tenant_id: str, gov_edges: list[RelationEdge]) -> None:
        """Replace generated SUPERSEDES / CONFLICTS_WITH governance edges for tenant_id in GraphStore."""
        if self.graph_store is None:
            return
        self.graph_store.delete_governance_edges(tenant_id, {"SUPERSEDES", "CONFLICTS_WITH"})
        for edge in gov_edges:
            self._add_gov_edge(tenant_id, edge.source_id, edge.relation, edge.target_id)

    def recompute_tenant(self, tenant_id: str) -> dict[str, str]:
        """Recompute lifecycle statuses (active/deprecated/expired/conflicted) for a tenant."""
        status_by_doc, conflicts_by_doc, gov_edges = self.compute_tenant_governance(tenant_id)
        self.apply_governance_edges(tenant_id, gov_edges)

        for (tid, did) in list(self._docs.keys()):
            if tid != tenant_id:
                continue
            final_status = status_by_doc.get(did, "active")
            conflict_ids = conflicts_by_doc.get(did, [])
            for chunk in self._chunks_by_doc.get((tid, did), []):
                chunk.lifecycle_status = final_status
                chunk.conflict_doc_ids = list(conflict_ids)

        return status_by_doc

    def _add_gov_edge(self, tenant_id: str, src: str, rel: str, tgt: str) -> None:
        assert self.graph_store is not None
        self.graph_store.upsert_entity(EntityNode(entity_id=src, name=src, entity_type="Document", tenant_id=tenant_id))
        self.graph_store.upsert_entity(EntityNode(entity_id=tgt, name=tgt, entity_type="Document", tenant_id=tenant_id))
        self.graph_store.upsert_edge(
            RelationEdge(
                source_id=src,
                relation=rel,
                target_id=tgt,
                doc_id=f"__gov__:{src}:{rel}:{tgt}",
                tenant_id=tenant_id,
                weight=1.0,
            )
        )

    def summarize_statuses(self, chunks: Iterable[CompiledChunk]) -> dict[str, int]:
        counts: dict[str, int] = defaultdict(int)
        seen_docs: set[tuple[str, str]] = set()
        now = self.current_reference_time()
        for ch in chunks:
            key = (ch.tenant_id, ch.doc_id)
            if key not in seen_docs:
                seen_docs.add(key)
                status = ch.lifecycle_status
                if status in {"active", "conflicted"} and is_expired_at(ch.expires_at, now):
                    status = "expired"
                counts[status] += 1
        return dict(counts)
