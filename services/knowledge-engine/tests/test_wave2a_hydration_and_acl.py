"""Wave 2A tests: Cold-restart auto-hydration, Neo4j ontology persistence, persistent delete, and strict ACL hardening."""

from __future__ import annotations

import json
import threading
import unittest
from unittest import mock
from urllib import request as urlrequest

from know_ai.compiler.neo4j_store import Neo4jGraphStore
from know_ai.engine import KnowledgeEngine
from know_ai.models import DocumentEnvelope, QueryRequest
from know_ai.retrieval.milvus_store import MilvusVectorStore, build_milvus_filter
from know_ai.retrieval.pipeline import is_chunk_authorized
from know_ai.retrieval.vector import DeterministicDenseEmbedder
from know_ai.server import create_http_server
from tests.test_production_adapters import FakeMilvusClient, FakeNeo4jDriver


class Wave2AHydrationAndACLTests(unittest.TestCase):
    def _build_corpus_docs(self) -> list[DocumentEnvelope]:
        return [
            DocumentEnvelope(
                doc_id="pol-data-retention-v1",
                doc_family="policy-data-retention",
                source="policy-portal",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "support"],
                version="v1.0",
                effective_at="2024-01-15T00:00:00Z",
                raw_content="# Data Retention Policy\nProduction audit logs must be retained for 90 days.",
                metadata={"title": "Data Retention v1", "policy_topic": "audit_log_retention"},
            ),
            DocumentEnvelope(
                doc_id="pol-data-retention-v2",
                doc_family="policy-data-retention",
                source="policy-portal",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "support"],
                version="v2.0",
                effective_at="2026-01-01T00:00:00Z",
                raw_content="# Data Retention Policy\nProduction audit logs must be retained for 365 days.",
                metadata={"title": "Data Retention v2", "policy_topic": "audit_log_retention"},
            ),
            DocumentEnvelope(
                doc_id="pol-vendor-sec",
                doc_family="policy-vendor-sec",
                source="policy-portal",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "security"],
                version="v1.0",
                effective_at="2026-02-10T00:00:00Z",
                raw_content="# Vendor VPN\nExternal vendor VPN session timeout must not exceed 8 hours.",
                metadata={"title": "Vendor VPN Sec", "policy_topic": "vendor_vpn_ttl", "policy_value": "8 hours"},
            ),
            DocumentEnvelope(
                doc_id="pol-vendor-ops",
                doc_family="policy-vendor-ops",
                source="policy-portal",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "security"],
                version="v1.0",
                effective_at="2026-02-14T00:00:00Z",
                raw_content="# Vendor VPN\nExternal vendor VPN session timeout allows up to 24 hours.",
                metadata={"title": "Vendor VPN Ops", "policy_topic": "vendor_vpn_ttl", "policy_value": "24 hours"},
            ),
            DocumentEnvelope(
                doc_id="arch-order-gateway",
                doc_family="arch-order-gateway",
                source="confluence",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "support"],
                version="v2.1",
                effective_at="2026-01-10T00:00:00Z",
                raw_content="# OrderGateway\nOrderGateway (订单网关) handles external payment APIs.\nDepends-On: TokenVault",
                metadata={"title": "OrderGateway Spec", "primary_entity": "OrderGateway", "entity_type": "Service", "depends_on": ["TokenVault"]},
            ),
            DocumentEnvelope(
                doc_id="arch-token-vault",
                doc_family="arch-token-vault",
                source="confluence",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "security"],
                version="v1.8",
                effective_at="2026-01-20T00:00:00Z",
                raw_content="# TokenVault\nTokenVault (令牌库) seals payment tokens with hardware envelope encryption.\nRequires: HSMCluster",
                metadata={"title": "TokenVault Spec", "primary_entity": "TokenVault", "entity_type": "Service", "requires": ["HSMCluster"]},
            ),
            DocumentEnvelope(
                doc_id="arch-hsm-cluster",
                doc_family="arch-hsm-cluster",
                source="confluence",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "security"],
                version="v3.0",
                effective_at="2026-02-05T00:00:00Z",
                raw_content="# HSMCluster\nHSMCluster (硬件安全模块) requires a 3-of-5 dual-custody quorum ceremony (仲裁要求) for master key recovery.",
                metadata={"title": "HSMCluster Spec", "primary_entity": "HSMCluster", "entity_type": "Component"},
            ),
            DocumentEnvelope(
                doc_id="sec-exec-ma-brief",
                doc_family="sec-exec-ma-brief",
                source="legal-vault",
                tenant_id="acme-corp",
                acl_scopes=["exec-confidential", "legal-restricted"],
                version="v1.0",
                effective_at="2026-04-01T00:00:00Z",
                raw_content="# Project Horizon\nConfidential acquisition price for Project Horizon is $145M USD.",
                metadata={"title": "Project Horizon M&A Brief", "primary_entity": "ProjectHorizon", "entity_type": "Policy"},
            ),
        ]

    def test_cold_restart_auto_hydration_restores_docs_bm25_graph_ontology_and_deletes(self) -> None:
        fake_milvus = FakeMilvusClient()
        fake_neo4j = FakeNeo4jDriver()
        embedder = DeterministicDenseEmbedder()

        terms = [
            {"entity_id": "OrderGateway", "name": "OrderGateway", "entity_type": "Service", "aliases": ["OGW", "订单网关"]},
            {"entity_id": "TokenVault", "name": "TokenVault", "entity_type": "Service", "aliases": ["TVS", "令牌库"]},
            {"entity_id": "HSMCluster", "name": "HSMCluster", "entity_type": "Component", "aliases": ["HSM", "硬件安全模块"]},
        ]

        # Instance 1: ingest ontology & documents into persistent Milvus + Neo4j
        vstore1 = MilvusVectorStore(uri="http://fake:19530", collection_name="wave2a_hyd", embedder=embedder, client=fake_milvus)
        gstore1 = Neo4jGraphStore(uri="bolt://fake:7687", driver=fake_neo4j)
        eng1 = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore1,
            graph_store=gstore1,
            reference_time="2026-06-01T00:00:00Z",
        )
        eng1.register_ontology("acme-corp", terms)
        docs = self._build_corpus_docs()
        expected_hashes: dict[str, str] = {}
        for doc in docs:
            eng1.compile_upsert(doc)
            expected_hashes[doc.doc_id] = doc.content_hash

        # Verify Neo4j persisted OntologyTerm nodes
        self.assertEqual(len(gstore1.load_ontology_terms("acme-corp")), 3)

        # Simulate cold container restart: completely fresh KnowledgeEngine wired to the same persistent stores
        vstore2 = MilvusVectorStore(uri="http://fake:19530", collection_name="wave2a_hyd", embedder=embedder, client=fake_milvus)
        gstore2 = Neo4jGraphStore(uri="bolt://fake:7687", driver=fake_neo4j)
        eng2 = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore2,
            graph_store=gstore2,
            reference_time="2026-06-01T00:00:00Z",
        )
        counts = eng2.hydrate_from_stores()
        self.assertEqual(counts["hydrated_docs"], len(docs))
        self.assertGreaterEqual(counts["hydrated_chunks"], len(docs))
        self.assertEqual(counts["hydrated_ontology_terms"], 3)

        # Exact content hashes and lifecycle statuses preserved after restart
        listed = {d["doc_id"]: d for d in eng2.list_documents(tenant_id="acme-corp")}
        self.assertEqual(set(listed.keys()), set(expected_hashes.keys()))
        for doc_id, h in expected_hashes.items():
            self.assertEqual(listed[doc_id]["content_hash"], h)
        self.assertEqual(listed["pol-data-retention-v1"]["lifecycle_status"], "deprecated")
        self.assertEqual(listed["pol-data-retention-v2"]["lifecycle_status"], "active")
        self.assertEqual(listed["pol-vendor-sec"]["lifecycle_status"], "conflicted")
        self.assertEqual(listed["pol-vendor-ops"]["lifecycle_status"], "conflicted")

        # V2 policy query works immediately with BM25 + Milvus hits (no re-ingest!)
        q_v2 = eng2.query(
            QueryRequest(
                query="How many days must production audit logs be retained?",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "support"],
            )
        )
        self.assertFalse(q_v2.abstained)
        self.assertIn("365 days", q_v2.answer)
        self.assertIn("pol-data-retention-v2", [c.doc_id for c in q_v2.citations])
        self.assertTrue(any("bm25" in rc["sources"] for rc in q_v2.retrieved_chunks))
        self.assertTrue(any("vector" in rc["sources"] for rc in q_v2.retrieved_chunks))

        # Chinese alias 2-hop query works immediately after restart (ontology + Neo4j graph hits!)
        q_zh = eng2.query(
            QueryRequest(
                query="订单网关通过令牌库间接依赖的硬件安全模块仲裁要求是什么？",
                tenant_id="acme-corp",
                acl_scopes=["engineering"],
            )
        )
        self.assertFalse(q_zh.abstained)
        self.assertIn("3-of-5", q_zh.answer)
        self.assertTrue(any("graph" in rc["sources"] for rc in q_zh.retrieved_chunks))

        # Verify /healthz and /internal/overview surface hydration counters
        server = create_http_server(eng2, host="127.0.0.1", port=0)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            with urlrequest.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5.0) as r:
                health = json.loads(r.read().decode("utf-8"))
            self.assertEqual(health["hydrated_docs"], len(docs))
            self.assertEqual(health["hydrated_chunks"], counts["hydrated_chunks"])
            self.assertEqual(health["hydrated_ontology_terms"], 3)

            with urlrequest.urlopen(f"http://127.0.0.1:{port}/internal/overview?tenant_id=acme-corp", timeout=5.0) as r:
                ov = json.loads(r.read().decode("utf-8"))
            self.assertEqual(ov["hydrated_docs"], len(docs))
            self.assertEqual(ov["hydrated_chunks"], counts["hydrated_chunks"])
            self.assertEqual(ov["hydrated_ontology_terms"], 3)
        finally:
            server.shutdown()
            server.server_close()
            th.join(timeout=2.0)

        # Persistent delete even when doc is absent from in-memory _docs (no phantom not_found!)
        eng_unhydrated = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore2,
            graph_store=gstore2,
            reference_time="2026-06-01T00:00:00Z",
        )
        del_res = eng_unhydrated.delete_document("arch-token-vault", tenant_id="acme-corp")
        self.assertEqual(del_res["status"], "deleted")
        self.assertEqual(vstore2.count_chunks(tenant_id="acme-corp", doc_id="arch-token-vault"), 0)
        # Repeat delete now returns not_found idempotently
        del_res2 = eng_unhydrated.delete_document("arch-token-vault", tenant_id="acme-corp")
        self.assertEqual(del_res2["status"], "not_found")

    def test_from_env_auto_hydrates_for_persistent_backends(self) -> None:
        fake_milvus = FakeMilvusClient()
        fake_neo4j = FakeNeo4jDriver()
        embedder = DeterministicDenseEmbedder()
        vstore_seed = MilvusVectorStore(uri="http://fake:19530", collection_name="auto_hyd", embedder=embedder, client=fake_milvus)
        gstore_seed = Neo4jGraphStore(uri="bolt://fake:7687", driver=fake_neo4j)
        eng_seed = KnowledgeEngine(embedder=embedder, vector_store=vstore_seed, graph_store=gstore_seed)
        eng_seed.register_ontology("acme-corp", [{"entity_id": "OrderGateway", "name": "OrderGateway", "aliases": ["订单网关"]}])
        eng_seed.compile_upsert(self._build_corpus_docs()[1])

        vstore_boot = MilvusVectorStore(uri="http://fake:19530", collection_name="auto_hyd", embedder=embedder, client=fake_milvus)
        gstore_boot = Neo4jGraphStore(uri="bolt://fake:7687", driver=fake_neo4j)
        with (
            mock.patch("know_ai.engine.create_vector_store_from_env", return_value=vstore_boot),
            mock.patch("know_ai.engine.create_graph_store_from_env", return_value=gstore_boot),
        ):
            eng_boot = KnowledgeEngine.from_env(reference_time="2026-06-01T00:00:00Z")
        self.assertEqual(eng_boot.hydration_status()["hydrated_docs"], 1)
        self.assertEqual(eng_boot.hydration_status()["hydrated_ontology_terms"], 1)

    def test_wildcard_acl_bypass_is_blocked_across_memory_and_milvus(self) -> None:
        secret_doc = self._build_corpus_docs()[-1]  # sec-exec-ma-brief ($145M)

        # 1. In-memory backend regression test
        mem_eng = KnowledgeEngine(reference_time="2026-06-01T00:00:00Z")
        mem_eng.compile_upsert(secret_doc)
        secret_chunk = next(iter(mem_eng._chunks.values()))
        self.assertFalse(is_chunk_authorized(secret_chunk, "acme-corp", ["*"]))
        self.assertFalse(is_chunk_authorized(secret_chunk, "acme-corp", ["engineering", "*"]))
        self.assertTrue(is_chunk_authorized(secret_chunk, "acme-corp", ["exec-confidential"]))

        resp_wild_mem = mem_eng.query(
            QueryRequest(
                query="What is the acquisition price in Project Horizon?",
                tenant_id="acme-corp",
                acl_scopes=["*"],
            )
        )
        self.assertTrue(resp_wild_mem.abstained)
        self.assertEqual(resp_wild_mem.retrieved_chunks, [])
        self.assertNotIn("145M", resp_wild_mem.answer)

        # 2. Milvus + Neo4j backend regression test
        expr = build_milvus_filter(tenant_id="acme-corp", acl_scopes=["*"], include_deprecated=False)
        self.assertIn('array_contains_any(acl_scopes, ["__public__"])', expr)

        fake_milvus = FakeMilvusClient()
        fake_neo4j = FakeNeo4jDriver()
        embedder = DeterministicDenseEmbedder()
        vstore = MilvusVectorStore(uri="http://fake:19530", collection_name="acl_test", embedder=embedder, client=fake_milvus)
        gstore = Neo4jGraphStore(uri="bolt://fake:7687", driver=fake_neo4j)
        prod_eng = KnowledgeEngine(embedder=embedder, vector_store=vstore, graph_store=gstore, reference_time="2026-06-01T00:00:00Z")
        prod_eng.compile_upsert(secret_doc)

        resp_wild_prod = prod_eng.query(
            QueryRequest(
                query="What is the acquisition price in Project Horizon?",
                tenant_id="acme-corp",
                acl_scopes=["*"],
            )
        )
        self.assertTrue(resp_wild_prod.abstained)
        self.assertEqual(resp_wild_prod.retrieved_chunks, [])
        self.assertNotIn("145M", resp_wild_prod.answer)

        # Authorized executive query still succeeds cleanly
        resp_exec = prod_eng.query(
            QueryRequest(
                query="What is the acquisition price in Project Horizon?",
                tenant_id="acme-corp",
                acl_scopes=["exec-confidential"],
            )
        )
        self.assertFalse(resp_exec.abstained)
        self.assertIn("145M", resp_exec.answer)
        self.assertIn("sec-exec-ma-brief", [c.doc_id for c in resp_exec.citations])


if __name__ == "__main__":
    unittest.main()
