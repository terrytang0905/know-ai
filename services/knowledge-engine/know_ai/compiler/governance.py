"""Version governance (active/deprecated/expired) and policy conflict detection."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import re
from typing import Iterable

from know_ai.compiler.ontology import InMemoryGraphStore
from know_ai.models import CompiledChunk, DocumentEnvelope, EntityNode, RelationEdge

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
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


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
        graph_store: InMemoryGraphStore | None = None,
        reference_time: str | None = None,
    ) -> None:
        self.graph_store = graph_store
        self.reference_time = _parse_iso_dt(reference_time)
        self._docs: dict[str, DocumentEnvelope] = {}
        self._chunks_by_doc: dict[str, list[CompiledChunk]] = {}

    def register_document(self, envelope: DocumentEnvelope, chunks: list[CompiledChunk]) -> None:
        self._docs[envelope.doc_id] = envelope
        self._chunks_by_doc[envelope.doc_id] = chunks
        self.recompute_tenant(envelope.tenant_id)

    def remove_document(self, doc_id: str) -> str | None:
        doc = self._docs.pop(doc_id, None)
        self._chunks_by_doc.pop(doc_id, None)
        if doc is None:
            return None
        self.recompute_tenant(doc.tenant_id)
        return doc.tenant_id

    def get_document_status(self, doc_id: str) -> str | None:
        chunks = self._chunks_by_doc.get(doc_id)
        if not chunks:
            return None
        return chunks[0].lifecycle_status

    def get_conflicts(self, doc_id: str) -> list[str]:
        chunks = self._chunks_by_doc.get(doc_id)
        if not chunks:
            return []
        return list(chunks[0].conflict_doc_ids)

    def recompute_tenant(self, tenant_id: str) -> dict[str, str]:
        """Recompute lifecycle statuses (active/deprecated/expired/conflicted) for a tenant."""
        now = self.reference_time or datetime.now(timezone.utc)
        tenant_docs = [d for d in self._docs.values() if d.tenant_id == tenant_id]

        # Clear previously generated governance edges for this tenant
        if self.graph_store is not None:
            self.graph_store.delete_governance_edges(tenant_id, {"SUPERSEDES", "CONFLICTS_WITH"})

        status_by_doc: dict[str, str] = {}
        conflicts_by_doc: dict[str, set[str]] = defaultdict(set)

        # 1. Group by doc_family to resolve active vs deprecated vs expired
        by_family: dict[str, list[DocumentEnvelope]] = defaultdict(list)
        for doc in tenant_docs:
            by_family[doc.doc_family].append(doc)

        active_docs: dict[str, DocumentEnvelope] = {}

        for family, docs in by_family.items():
            non_expired: list[DocumentEnvelope] = []
            for doc in docs:
                exp = _parse_iso_dt(doc.expires_at)
                if exp is not None and exp < now:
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
                if self.graph_store is not None:
                    self._add_gov_edge(tenant_id, winner.doc_id, "SUPERSEDES", older.doc_id)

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

        # 3. Apply statuses and conflict links back onto compiled chunks
        for doc in tenant_docs:
            did = doc.doc_id
            conflict_ids = sorted(conflicts_by_doc.get(did, set()))
            final_status = status_by_doc.get(did, "active")
            if conflict_ids and final_status == "active":
                final_status = "conflicted"
                if self.graph_store is not None:
                    for other_id in conflict_ids:
                        if did < other_id:
                            self._add_gov_edge(tenant_id, did, "CONFLICTS_WITH", other_id)

            status_by_doc[did] = final_status
            for chunk in self._chunks_by_doc.get(did, []):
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
        seen_docs: set[str] = set()
        for ch in chunks:
            if ch.doc_id not in seen_docs:
                seen_docs.add(ch.doc_id)
                counts[ch.lifecycle_status] += 1
        return dict(counts)
