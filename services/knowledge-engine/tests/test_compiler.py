"""Unit tests for Markdown/table compiler, ontology graph, and version governance."""

from __future__ import annotations

import unittest

from know_ai.compiler import (
    InMemoryGraphStore,
    MarkdownStructureParser,
    OntologyGraphBuilder,
    VersionGovernanceEngine,
)
from know_ai.models import DocumentEnvelope


class CompilerTests(unittest.TestCase):
    def test_table_chunking_preserves_headers_on_split(self) -> None:
        rows = "\n".join(f"| svc-{i} | {10 + i} ms | 99.9% |" for i in range(7))
        md = f"""# Service Matrix

## Latency Table
| Service | P95 | SLO |
| --- | --- | --- |
{rows}

## Notes
Follow up with SRE for overrides.
"""
        env = DocumentEnvelope(
            doc_id="doc-tbl",
            doc_family="doc-tbl",
            source="test",
            tenant_id="t1",
            acl_scopes=["eng"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content=md,
        )
        parser = MarkdownStructureParser(max_table_rows=3)
        chunks = parser.compile_document(env)

        table_chunks = [c for c in chunks if c.chunk_type == "table"]
        self.assertEqual(len(table_chunks), 3)  # 3 + 3 + 1 rows
        for tc in table_chunks:
            self.assertEqual(tc.section_path, "Service Matrix > Latency Table")
            lines = tc.text.splitlines()
            self.assertEqual(lines[0], "| Service | P95 | SLO |")
            self.assertEqual(lines[1], "| --- | --- | --- |")
            self.assertGreaterEqual(len(lines), 3)

        prose_chunks = [c for c in chunks if c.chunk_type == "text"]
        self.assertEqual(len(prose_chunks), 1)
        self.assertEqual(prose_chunks[0].section_path, "Service Matrix > Notes")

    def test_heading_only_and_empty_boundary(self) -> None:
        parser = MarkdownStructureParser()
        env = DocumentEnvelope(
            doc_id="empty-doc",
            doc_family="empty-doc",
            source="test",
            tenant_id="t1",
            acl_scopes=["eng"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="",
        )
        self.assertEqual(parser.compile_document(env), [])

    def test_ontology_alias_resolution_and_multihop_expansion(self) -> None:
        store = InMemoryGraphStore()
        builder = OntologyGraphBuilder(store)
        builder.register_ontology_terms(
            "t1",
            [
                {"entity_id": "OrderGateway", "name": "OrderGateway", "entity_type": "Service", "aliases": ["OGW", "订单网关"]},
                {"entity_id": "TokenVault", "name": "TokenVault", "entity_type": "Service", "aliases": ["TVS"]},
                {"entity_id": "HSMCluster", "name": "HSMCluster", "entity_type": "Component", "aliases": ["HSM"]},
                {"entity_id": "Go", "name": "Go", "entity_type": "Language", "aliases": ["go"]},
            ],
        )

        # Short alias word boundary check: 'go' must NOT match 'governance'
        self.assertEqual(store.resolve_entities("t1", "policy governance review"), [])
        self.assertIn("OrderGateway", store.resolve_entities("t1", "订单网关 latency issue"))

        parser = MarkdownStructureParser()
        d1 = DocumentEnvelope(
            doc_id="d1",
            doc_family="d1",
            source="test",
            tenant_id="t1",
            acl_scopes=["eng"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# OGW\nDepends-On: TokenVault\nHandles orders.",
            metadata={"primary_entity": "OrderGateway"},
        )
        d2 = DocumentEnvelope(
            doc_id="d2",
            doc_family="d2",
            source="test",
            tenant_id="t1",
            acl_scopes=["eng"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# TVS\nRequires: HSMCluster\nSeals keys.",
            metadata={"primary_entity": "TokenVault"},
        )
        d3 = DocumentEnvelope(
            doc_id="d3",
            doc_family="d3",
            source="test",
            tenant_id="t1",
            acl_scopes=["eng"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# HSM\nHardware module quorum 3-of-5.",
            metadata={"primary_entity": "HSMCluster"},
        )
        for doc in (d1, d2, d3):
            builder.index_document(doc, parser.compile_document(doc))

        ent_scores, ent_paths, chunk_scores, _ = store.expand_subgraph("t1", ["OrderGateway"], max_hops=2)
        self.assertIn("TokenVault", ent_scores)
        self.assertIn("HSMCluster", ent_scores)
        self.assertTrue(any("HSMCluster" in p for p in ent_paths["HSMCluster"]))
        self.assertIn("t1::d3::000", chunk_scores)

        # Delete d2 -> removes TokenVault -> HSMCluster bridge edge
        store.delete_document("t1", "d2")
        ent_scores_after, _, _, _ = store.expand_subgraph("t1", ["OrderGateway"], max_hops=2)
        self.assertNotIn("HSMCluster", ent_scores_after)

    def test_version_deprecation_expiration_and_conflict_detection(self) -> None:
        store = InMemoryGraphStore()
        gov = VersionGovernanceEngine(store, reference_time="2026-06-01T00:00:00Z")
        parser = MarkdownStructureParser()

        v1 = DocumentEnvelope(
            doc_id="pol-ret-v1",
            doc_family="pol-ret",
            source="policy",
            tenant_id="t1",
            acl_scopes=["eng"],
            version="v1.0",
            effective_at="2024-01-01T00:00:00Z",
            raw_content="# Retention\nRetain logs for 180 days.",
        )
        v2 = DocumentEnvelope(
            doc_id="pol-ret-v2",
            doc_family="pol-ret",
            source="policy",
            tenant_id="t1",
            acl_scopes=["eng"],
            version="v2.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# Retention\nRetain logs for 365 days.",
        )
        exp = DocumentEnvelope(
            doc_id="pol-temp",
            doc_family="pol-temp",
            source="policy",
            tenant_id="t1",
            acl_scopes=["eng"],
            version="v1.0",
            effective_at="2025-01-01T00:00:00Z",
            expires_at="2025-12-31T00:00:00Z",
            raw_content="# Temp Waiver\nTemporary exception.",
        )
        c1 = DocumentEnvelope(
            doc_id="pol-vpn-a",
            doc_family="pol-vpn-a",
            source="policy",
            tenant_id="t1",
            acl_scopes=["eng"],
            version="v1.0",
            effective_at="2026-02-01T00:00:00Z",
            raw_content="# VPN Sec\nVPN timeout must be 8 hours.",
            metadata={"policy_topic": "vpn_ttl", "policy_value": "8 hours"},
        )
        c2 = DocumentEnvelope(
            doc_id="pol-vpn-b",
            doc_family="pol-vpn-b",
            source="policy",
            tenant_id="t1",
            acl_scopes=["eng"],
            version="v1.0",
            effective_at="2026-02-02T00:00:00Z",
            raw_content="# VPN Ops\nVPN timeout may be 24 hours.",
            metadata={"policy_topic": "vpn_ttl", "policy_value": "24 hours"},
        )

        for doc in (v1, v2, exp, c1, c2):
            gov.register_document(doc, parser.compile_document(doc))

        self.assertEqual(gov.get_document_status("pol-ret-v1"), "deprecated")
        self.assertEqual(gov.get_document_status("pol-ret-v2"), "active")
        self.assertEqual(gov.get_document_status("pol-temp"), "expired")
        self.assertEqual(gov.get_document_status("pol-vpn-a"), "conflicted")
        self.assertEqual(gov.get_document_status("pol-vpn-b"), "conflicted")
        self.assertEqual(gov.get_conflicts("pol-vpn-a"), ["pol-vpn-b"])

        # Removing one side of conflict clears conflict status on the remaining active doc
        gov.remove_document("pol-vpn-b")
        self.assertEqual(gov.get_document_status("pol-vpn-a"), "active")
        self.assertEqual(gov.get_conflicts("pol-vpn-a"), [])


if __name__ == "__main__":
    unittest.main()
