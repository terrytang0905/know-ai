"""Phase 3A tests: Multi-KB spaces, multi-format document parsing, KB isolation, cascade delete, and cold-restart hydration."""

from __future__ import annotations

import json
import threading
import unittest
from urllib import error as urlerror, request as urlrequest

from know_ai.compiler.neo4j_store import Neo4jGraphStore
from know_ai.compiler.parser import MarkdownStructureParser, parse_uploaded_document
from know_ai.engine import KnowledgeEngine
from know_ai.models import DocumentEnvelope, KnowledgeBase, QueryRequest
from know_ai.retrieval.milvus_store import MilvusVectorStore
from know_ai.retrieval.vector import DeterministicDenseEmbedder
from know_ai.server import create_http_server
from tests.test_production_adapters import FakeMilvusClient, FakeNeo4jDriver


class Phase3AKBAndUploadTests(unittest.TestCase):
    def test_multi_format_parser_and_header_preserved_csv_chunking(self) -> None:
        # 1. Markdown passthrough
        fmt_md, md_out = parse_uploaded_document("policy.md", "# Title\nHello world.")
        self.assertEqual(fmt_md, "md")
        self.assertIn("# Title", md_out)

        # 2. Structured TXT parsing
        txt_raw = "QUARTERLY POLICY\n================\n\nAPPROVALS:\nExpenses over $5000 require CFO approval.\n"
        fmt_txt, txt_md = parse_uploaded_document("finance_notes.txt", txt_raw)
        self.assertEqual(fmt_txt, "txt")
        self.assertIn("# QUARTERLY POLICY", txt_md)
        self.assertIn("## Approvals", txt_md)
        self.assertIn("CFO approval", txt_md)

        # 3. Large CSV -> Markdown table -> header preserved on EVERY chunk!
        csv_lines = ["Tier,Response_SLA,Monthly_Fee_USD"]
        for i in range(1, 28):
            csv_lines.append(f"Tier-{i},{i * 5}m,${i * 100}")
        fmt_csv, csv_md = parse_uploaded_document("sla_pricing.csv", "\n".join(csv_lines))
        self.assertEqual(fmt_csv, "csv")
        self.assertIn("| Tier | Response_SLA | Monthly_Fee_USD |", csv_md)

        parser = MarkdownStructureParser(max_table_rows=10)
        env = DocumentEnvelope(
            doc_id="csv-sla-pricing",
            doc_family="csv-sla-pricing",
            source="upload",
            tenant_id="acme-corp",
            kb_id="finance-ops",
            source_format="csv",
            acl_scopes=["finance", "engineering"],
            version="v1.0",
            effective_at="2026-06-01T00:00:00Z",
            raw_content="\n".join(csv_lines),
            metadata={"filename": "sla_pricing.csv"},
        )
        chunks = parser.compile_document(env)
        self.assertEqual(len(chunks), 3)
        for ch in chunks:
            self.assertEqual(ch.chunk_type, "table")
            self.assertEqual(ch.kb_id, "finance-ops")
            self.assertTrue(
                ch.text.startswith("| Tier | Response_SLA | Monthly_Fee_USD |"),
                f"Expected preserved CSV header in chunk {ch.chunk_id}, got: {ch.text[:80]}",
            )

        # 4. JSON flattening (object & array)
        json_payload = json.dumps(
            {
                "service": "BillingCore",
                "sla": {"uptime": "99.99%", "credit_cap": "25%"},
                "contacts": ["billing-oncall@acme.internal", "finance-ops@acme.internal"],
            }
        )
        fmt_json, json_md = parse_uploaded_document("billing_sla.json", json_payload)
        self.assertEqual(fmt_json, "json")
        self.assertIn("## sla", json_md)
        self.assertIn("99.99%", json_md)
        self.assertIn("billing-oncall@acme.internal", json_md)

        # 5. Reject unsupported formats, empty payloads, and malformed JSON
        with self.assertRaises(ValueError):
            parse_uploaded_document("malware.exe", "binary")
        with self.assertRaises(ValueError):
            parse_uploaded_document("empty.md", "   \n  ")
        with self.assertRaises(ValueError):
            parse_uploaded_document("broken.json", "{not valid json")

    def test_multi_kb_isolation_cascade_delete_and_cold_restart_hydration(self) -> None:
        fake_milvus = FakeMilvusClient()
        fake_neo4j = FakeNeo4jDriver()
        embedder = DeterministicDenseEmbedder()

        vstore1 = MilvusVectorStore(
            uri="http://fake:19530",
            collection_name="phase3a_kb",
            embedder=embedder,
            client=fake_milvus,
            connect_retries=1,
        )
        gstore1 = Neo4jGraphStore(
            uri="bolt://fake:7687",
            driver=fake_neo4j,
            connect_retries=1,
        )
        eng1 = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore1,
            graph_store=gstore1,
            reference_time="2026-06-01T00:00:00Z",
        )

        # Auto-provision default KB on list_kbs
        kbs_initial = eng1.list_kbs("acme-corp")
        self.assertEqual([k["kb_id"] for k in kbs_initial], ["default"])

        # Cannot delete default KB
        with self.assertRaises(ValueError):
            eng1.delete_kb("acme-corp", "default")

        # Create custom KB finance-ops
        created = eng1.upsert_kb(
            KnowledgeBase(
                kb_id="finance-ops",
                tenant_id="acme-corp",
                name="Finance Operations",
                description="Pricing tables, invoicing SLAs, and treasury policies.",
                default_acl_scopes=["finance", "engineering"],
                source_tags=["finance", "sla"],
            )
        )
        self.assertEqual(created["kb_id"], "finance-ops")
        self.assertEqual(created["doc_count"], 0)

        # Upsert one doc into default KB and CSV + MD docs into finance-ops KB (with graph edge!)
        eng1.compile_upsert(
            DocumentEnvelope(
                doc_id="default-retention-v2",
                doc_family="policy-retention",
                source="policy-portal",
                tenant_id="acme-corp",
                kb_id="default",
                acl_scopes=["engineering", "finance"],
                version="v2.0",
                effective_at="2026-01-01T00:00:00Z",
                raw_content="# Audit Retention\nProduction audit logs must be retained for 365 days.",
            )
        )
        eng1.compile_upsert(
            DocumentEnvelope(
                doc_id="fin-sla-pricing",
                doc_family="fin-sla-pricing",
                source="upload",
                tenant_id="acme-corp",
                kb_id="finance-ops",
                source_format="csv",
                acl_scopes=["engineering", "finance"],
                version="v1.0",
                effective_at="2026-05-01T00:00:00Z",
                raw_content="Tier,Response_SLA,Credit_Cap\nEnterprise-Platinum,15m,30%\nEnterprise-Gold,60m,15%\n",
                metadata={"filename": "sla_pricing.csv", "primary_entity": "FinancePricingTable"},
            )
        )
        eng1.compile_upsert(
            DocumentEnvelope(
                doc_id="fin-treasury-policy",
                doc_family="fin-treasury-policy",
                source="upload",
                tenant_id="acme-corp",
                kb_id="finance-ops",
                source_format="md",
                acl_scopes=["engineering", "finance"],
                version="v1.0",
                effective_at="2026-05-02T00:00:00Z",
                raw_content="# Treasury Wire Policy\nWire transfers above $250,000 require dual Treasury approval.\nDepends-On: FinancePricingTable",
                metadata={"primary_entity": "TreasuryWirePolicy", "depends_on": ["FinancePricingTable"]},
            )
        )

        # Verify Neo4j persisted :KnowledgeBase and :Chunk.kb_id
        self.assertEqual([k.kb_id for k in gstore1.list_kbs("acme-corp")], ["finance-ops"])
        self.assertTrue(any(c.get("kb_id") == "finance-ops" for c in fake_neo4j.chunks.values()))

        # Scoped query to finance-ops -> hits uploaded CSV/MD docs, never default KB
        q_fin = eng1.query(
            QueryRequest(
                query="What is the Enterprise-Platinum Response_SLA and Credit_Cap?",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "finance"],
                kb_ids=["finance-ops"],
            )
        )
        self.assertFalse(q_fin.abstained)
        self.assertTrue(all(rc["kb_id"] == "finance-ops" for rc in q_fin.retrieved_chunks))
        self.assertIn("15m", q_fin.answer)

        # Scoped query to default KB -> MUST NOT leak finance-ops docs
        q_def_leak = eng1.query(
            QueryRequest(
                query="What is the Enterprise-Platinum Response_SLA and Credit_Cap?",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "finance"],
                kb_ids=["default"],
            )
        )
        self.assertTrue(all(rc["kb_id"] == "default" for rc in q_def_leak.retrieved_chunks))
        self.assertNotIn("fin-sla-pricing", [rc["doc_id"] for rc in q_def_leak.retrieved_chunks])
        self.assertNotIn("15m", q_def_leak.answer)

        # Cold-restart hydration: brand-new engine wired to same persistent Milvus + Neo4j
        vstore2 = MilvusVectorStore(
            uri="http://fake:19530",
            collection_name="phase3a_kb",
            embedder=embedder,
            client=fake_milvus,
            connect_retries=1,
        )
        gstore2 = Neo4jGraphStore(
            uri="bolt://fake:7687",
            driver=fake_neo4j,
            connect_retries=1,
        )
        eng2 = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore2,
            graph_store=gstore2,
            reference_time="2026-06-01T00:00:00Z",
        )
        hyd = eng2.hydrate_from_stores()
        self.assertEqual(hyd["hydrated_docs"], 3)
        self.assertEqual(hyd["hydrated_kbs"], 1)

        kbs_after = {k["kb_id"]: k for k in eng2.list_kbs("acme-corp")}
        self.assertIn("default", kbs_after)
        self.assertIn("finance-ops", kbs_after)
        self.assertEqual(kbs_after["finance-ops"]["name"], "Finance Operations")
        self.assertEqual(kbs_after["finance-ops"]["doc_count"], 2)
        self.assertEqual(kbs_after["default"]["doc_count"], 1)

        # Post-restart scoped query still hits finance-ops CSV doc and isolates from default
        q_fin_after = eng2.query(
            QueryRequest(
                query="What is the Enterprise-Platinum Response_SLA and Credit_Cap?",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "finance"],
                kb_ids=["finance-ops"],
            )
        )
        self.assertFalse(q_fin_after.abstained)
        self.assertIn("15m", q_fin_after.answer)
        self.assertTrue(all(rc["kb_id"] == "finance-ops" for rc in q_fin_after.retrieved_chunks))

        # Cascade-delete finance-ops -> removes its docs from BM25, Milvus, Neo4j, and KB metadata; default intact!
        del_res = eng2.delete_kb("acme-corp", "finance-ops")
        self.assertEqual(del_res["status"], "deleted")
        self.assertEqual(del_res["deleted_docs"], 2)
        self.assertEqual([k["kb_id"] for k in eng2.list_kbs("acme-corp")], ["default"])
        self.assertEqual(vstore2.count_chunks(tenant_id="acme-corp", doc_id="fin-sla-pricing"), 0)
        self.assertEqual(vstore2.count_chunks(tenant_id="acme-corp", doc_id="fin-treasury-policy"), 0)
        self.assertEqual(vstore2.count_chunks(tenant_id="acme-corp", doc_id="default-retention-v2"), 1)
        self.assertEqual(len(gstore2.list_kbs("acme-corp")), 0)

        # Idempotent second delete succeeds cleanly without error
        del_again = eng2.delete_kb("acme-corp", "finance-ops")
        self.assertEqual(del_again["status"], "not_found")

    def test_internal_http_kb_endpoints_and_status_filters(self) -> None:
        eng = KnowledgeEngine(reference_time="2026-06-01T00:00:00Z")
        srv = create_http_server(eng, host="127.0.0.1", port=0)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        base = f"http://127.0.0.1:{port}"

        def req_json(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
            data = json.dumps(body).encode("utf-8") if body is not None else None
            r = urlrequest.Request(
                base + path,
                data=data,
                method=method,
                headers={"Content-Type": "application/json"},
            )
            try:
                with urlrequest.urlopen(r, timeout=5.0) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urlerror.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        try:
            # Create KB
            code, kb = req_json(
                "POST",
                "/internal/kbs",
                {
                    "kb_id": "hr-handbook",
                    "tenant_id": "acme-corp",
                    "name": "HR Handbook",
                    "default_acl_scopes": ["public"],
                },
            )
            self.assertEqual(code, 200)
            self.assertEqual(kb["kb_id"], "hr-handbook")

            # Upsert v1 + v2 into hr-handbook -> v1 becomes deprecated, v2 active
            for ver, days in (("v1.0", "15 days"), ("v2.0", "20 days")):
                c, _ = req_json(
                    "POST",
                    "/internal/compile_upsert",
                    {
                        "doc_id": f"hr-pto-{ver}",
                        "doc_family": "hr-pto-policy",
                        "source": "upload",
                        "tenant_id": "acme-corp",
                        "kb_id": "hr-handbook",
                        "source_format": "txt",
                        "acl_scopes": ["public"],
                        "version": ver,
                        "effective_at": "2026-01-01T00:00:00Z" if ver == "v1.0" else "2026-05-01T00:00:00Z",
                        "raw_content": f"PTO POLICY:\nEmployees receive {days} of paid vacation per year.",
                    },
                )
                self.assertEqual(c, 200)

            # Filter documents by lifecycle status
            code_act, docs_act = req_json("GET", "/internal/kbs/hr-handbook/documents?tenant_id=acme-corp&status=active")
            self.assertEqual(code_act, 200)
            self.assertEqual([d["doc_id"] for d in docs_act["documents"]], ["hr-pto-v2.0"])

            code_dep, docs_dep = req_json("GET", "/internal/kbs/hr-handbook/documents?tenant_id=acme-corp&status=deprecated")
            self.assertEqual(code_dep, 200)
            self.assertEqual([d["doc_id"] for d in docs_dep["documents"]], ["hr-pto-v1.0"])

            # Deleting default KB returns HTTP 400
            code_def, _ = req_json("DELETE", "/internal/kbs/default?tenant_id=acme-corp")
            self.assertEqual(code_def, 400)

            # Deleting hr-handbook cascades cleanly
            code_del, res_del = req_json("DELETE", "/internal/kbs/hr-handbook?tenant_id=acme-corp")
            self.assertEqual(code_del, 200)
            self.assertEqual(res_del["deleted_docs"], 2)
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
