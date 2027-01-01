"""Unit tests for hybrid retrieval, ACL isolation, idempotency, reranking, and abstention."""

from __future__ import annotations

import unittest

from know_ai.engine import KnowledgeEngine
from know_ai.eval.corpus_loader import load_corpus_into_engine
from know_ai.models import DocumentEnvelope, QueryRequest
from know_ai.retrieval.pipeline import PipelineConfig


class RetrievalAndGenerationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.engine, cls.manifest = load_corpus_into_engine()

    def test_idempotent_upsert_and_delete(self) -> None:
        eng = KnowledgeEngine()
        env = DocumentEnvelope(
            doc_id="idem-1",
            doc_family="idem-1",
            source="test",
            tenant_id="t1",
            acl_scopes=["eng"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# Idempotency\nCode `ERR_IDEM_100` means duplicate.",
        )
        r1 = eng.compile_upsert(env)
        r2 = eng.compile_upsert(env)
        self.assertEqual(r1["status"], "upserted")
        self.assertEqual(r2["status"], "unchanged")
        self.assertEqual(eng.stats()["write_count"], 1)
        self.assertEqual(eng.stats()["noop_count"], 1)

        d1 = eng.delete_document("idem-1", tenant_id="t1")
        d2 = eng.delete_document("idem-1", tenant_id="t1")
        self.assertEqual(d1["status"], "deleted")
        self.assertEqual(d2["status"], "not_found")

    def test_delete_rejects_cross_tenant(self) -> None:
        eng = KnowledgeEngine()
        eng.compile_upsert(
            DocumentEnvelope(
                doc_id="tenant-doc",
                doc_family="tenant-doc",
                source="test",
                tenant_id="tenant-a",
                acl_scopes=["eng"],
                version="v1.0",
                effective_at="2026-01-01T00:00:00Z",
                raw_content="# Secret\nTenant A data `ERR_TENA_900`.",
            )
        )
        res = eng.delete_document("tenant-doc", tenant_id="tenant-b")
        self.assertEqual(res["status"], "not_found")
        # Tenant A document must remain completely unaffected and retrievable
        docs_a = eng.list_documents(tenant_id="tenant-a")
        self.assertEqual(len(docs_a), 1)
        q_a = eng.query(QueryRequest(query="ERR_TENA_900", tenant_id="tenant-a", acl_scopes=["eng"]))
        self.assertFalse(q_a.abstained)
        self.assertIn("ERR_TENA_900", q_a.answer)

    def test_acl_isolation_blocks_unauthorized_and_allows_authorized(self) -> None:
        unauth = self.engine.query(
            QueryRequest(
                query="What is the acquisition price in Project Horizon?",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "support"],
            )
        )
        self.assertTrue(unauth.abstained)
        self.assertNotIn("sec-exec-ma-brief", [c["doc_id"] for c in unauth.retrieved_chunks])
        self.assertNotIn("145M", unauth.answer)

        auth = self.engine.query(
            QueryRequest(
                query="What is the acquisition price in Project Horizon?",
                tenant_id="acme-corp",
                acl_scopes=["exec-confidential"],
            )
        )
        self.assertFalse(auth.abstained)
        self.assertIn("sec-exec-ma-brief", [c.doc_id for c in auth.citations])
        self.assertIn("145M", auth.answer)

        wrong_tenant = self.engine.query(
            QueryRequest(
                query="What is the acquisition price in Project Horizon?",
                tenant_id="other-tenant",
                acl_scopes=["exec-confidential"],
            )
        )
        self.assertTrue(wrong_tenant.abstained)
        self.assertEqual(wrong_tenant.abstention_reason, "no_authorized_evidence")

    def test_deprecated_version_filtered_by_default_and_accessible_when_requested(self) -> None:
        resp_active = self.engine.query(
            QueryRequest(
                query="How many days must production audit logs be retained?",
                tenant_id="acme-corp",
                acl_scopes=["engineering"],
            )
        )
        self.assertFalse(resp_active.abstained)
        self.assertIn("pol-data-retention-v2", [c.doc_id for c in resp_active.citations])
        self.assertNotIn("pol-data-retention-v1", [c["doc_id"] for c in resp_active.retrieved_chunks])
        self.assertIn("365 days", resp_active.answer)

        resp_hist = self.engine.query(
            QueryRequest(
                query="Under legacy policy v1.0 how many days were audit logs retained?",
                tenant_id="acme-corp",
                acl_scopes=["engineering"],
                include_deprecated=True,
            )
        )
        self.assertIn("pol-data-retention-v1", [c["doc_id"] for c in resp_hist.retrieved_chunks])

    def test_conflict_warning_surfaced(self) -> None:
        resp = self.engine.query(
            QueryRequest(
                query="What is the external vendor VPN session timeout policy?",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "security"],
            )
        )
        self.assertFalse(resp.abstained)
        self.assertTrue(len(resp.conflict_warnings) >= 1)
        self.assertIn("pol-vendor-access-ops", resp.conflict_warnings[0])
        self.assertIn("pol-vendor-access-sec", resp.conflict_warnings[0])

    def test_abstention_on_missing_code_and_unanswerable_query(self) -> None:
        resp_code = self.engine.query(
            QueryRequest(
                query="How do I fix ERR_NONEXISTENT_999 in billing?",
                tenant_id="acme-corp",
                acl_scopes=["engineering"],
            )
        )
        self.assertTrue(resp_code.abstained)
        self.assertEqual(resp_code.abstention_reason, "unsupported_identifier")

        resp_ood = self.engine.query(
            QueryRequest(
                query="What is the cafeteria sushi menu in Reykjavik?",
                tenant_id="acme-corp",
                acl_scopes=["engineering"],
            )
        )
        self.assertTrue(resp_ood.abstained)
        self.assertIn(resp_ood.abstention_reason, {"low_rerank_confidence", "unsupported_fact", "no_authorized_evidence"})

    def test_latency_breakdown_populated(self) -> None:
        resp = self.engine.query(
            QueryRequest(
                query="What are the P95 latency SLO targets for TokenVault?",
                tenant_id="acme-corp",
                acl_scopes=["engineering"],
            ),
            config=PipelineConfig(),
        )
        self.assertGreaterEqual(resp.latency_ms.bm25_ms, 0.0)
        self.assertGreaterEqual(resp.latency_ms.vector_ms, 0.0)
        self.assertGreaterEqual(resp.latency_ms.graph_ms, 0.0)
        self.assertGreaterEqual(resp.latency_ms.rerank_ms, 0.0)
        self.assertGreater(resp.latency_ms.total_ms, 0.0)

    def test_invalid_inputs_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self.engine.query(QueryRequest(query="", tenant_id="acme-corp", acl_scopes=["engineering"]))
        with self.assertRaises(ValueError):
            self.engine.query(QueryRequest(query="hello", tenant_id="", acl_scopes=["engineering"]))


if __name__ == "__main__":
    unittest.main()
