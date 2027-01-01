"""Phase 4A regression and fault-injection tests (P0-2, P0-3, P1-1)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest

from know_ai.compiler.neo4j_store import Neo4jGraphStore
from know_ai.compiler.ontology import InMemoryGraphStore
from know_ai.engine import KnowledgeEngine
from know_ai.memory.engine import MemoryEngine
from know_ai.memory.store import InMemoryMemoryVectorStore
from know_ai.models import CompiledChunk, DocumentEnvelope, QueryRequest, compute_envelope_hash, parse_iso_dt
from know_ai.retrieval.milvus_store import MilvusVectorStore
from know_ai.retrieval.vector import DeterministicDenseEmbedder, InMemoryVectorStore
from know_ai.skills.engine import SkillEngine
from know_ai.skills.store import InMemorySkillVectorStore
from tests.test_production_adapters import FakeMilvusClient, FakeNeo4jDriver


class FaultInjectingVectorStore(InMemoryVectorStore):
    """In-memory vector store that can inject deterministic failures on specific upsert calls."""

    def __init__(self, embedder=None) -> None:
        super().__init__(embedder=embedder)
        self.upsert_calls = 0
        self.fail_on_call_numbers: set[int] = set()

    def upsert_chunks(self, chunks: list[CompiledChunk]) -> None:
        self.upsert_calls += 1
        if self.upsert_calls in self.fail_on_call_numbers:
            raise RuntimeError(f"injected vector store failure on call #{self.upsert_calls}")
        super().upsert_chunks(chunks)


class FaultInjectingGraphStore(InMemoryGraphStore):
    """In-memory graph store that can inject deterministic failures on entity/edge writes."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_next_entity_write = False
        self.fail_next_gov_edge_write = False

    def upsert_entity(self, node) -> None:
        if self.fail_next_entity_write:
            self.fail_next_entity_write = False
            raise RuntimeError("injected graph store entity failure")
        super().upsert_entity(node)

    def upsert_edge(self, edge) -> None:
        if self.fail_next_gov_edge_write and edge.doc_id.startswith("__gov__:"):
            self.fail_next_gov_edge_write = False
            raise RuntimeError("injected graph store governance edge failure")
        super().upsert_edge(edge)


class FaultInjectingMemoryVectorStore(InMemoryMemoryVectorStore):
    def __init__(self, embedder=None) -> None:
        super().__init__(embedder=embedder)
        self.fail_once = False

    def upsert_memory(self, item) -> None:
        if self.fail_once:
            self.fail_once = False
            raise RuntimeError("injected memory vector write failure")
        super().upsert_memory(item)


class FaultInjectingSkillVectorStore(InMemorySkillVectorStore):
    def __init__(self, embedder=None) -> None:
        super().__init__(embedder=embedder)
        self.fail_once = False

    def upsert_skill(self, skill) -> None:
        if self.fail_once:
            self.fail_once = False
            raise RuntimeError("injected skill vector write failure")
        super().upsert_skill(skill)


class Phase4AHardeningTests(unittest.TestCase):
    # --- [P0-2] Cross-tenant same doc_id isolation ---

    def _run_cross_tenant_same_doc_id_scenario(self, use_prod_fakes: bool) -> None:
        embedder = DeterministicDenseEmbedder()
        if use_prod_fakes:
            milvus_client = FakeMilvusClient()
            neo4j_driver = FakeNeo4jDriver()
            vstore = MilvusVectorStore(
                uri="http://fake:19530",
                collection_name="phase4a_chunks",
                embedder=embedder,
                client=milvus_client,
                connect_retries=1,
                connect_backoff_sec=0.0,
            )
            gstore = Neo4jGraphStore(
                uri="bolt://fake:7687",
                driver=neo4j_driver,
                connect_retries=1,
                connect_backoff_sec=0.0,
            )
        else:
            vstore = InMemoryVectorStore(embedder)
            gstore = InMemoryGraphStore()

        eng = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore,
            graph_store=gstore,
            reference_time="2026-06-01T00:00:00Z",
        )

        doc_a = DocumentEnvelope(
            doc_id="handbook-001",
            doc_family="handbook-family",
            source="wiki",
            tenant_id="tenant-alpha",
            acl_scopes=["engineering"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# Alpha Handbook\nAlpha deploy window is Tuesday 03:00 UTC (`CODE_ALPHA_101`).",
        )
        doc_b = DocumentEnvelope(
            doc_id="handbook-001",
            doc_family="handbook-family",
            source="wiki",
            tenant_id="tenant-beta",
            acl_scopes=["engineering"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# Beta Handbook\nBeta deploy window is Friday 19:00 UTC (`CODE_BETA_202`).",
        )

        r_a = eng.compile_upsert(doc_a)
        r_b = eng.compile_upsert(doc_b)
        self.assertEqual(r_a["status"], "upserted")
        self.assertEqual(r_b["status"], "upserted")

        # Coexistence counts must be 1 / 1 (total 2), never overwritten to 0 / 1
        docs_a = eng.list_documents(tenant_id="tenant-alpha")
        docs_b = eng.list_documents(tenant_id="tenant-beta")
        docs_all = eng.list_documents()
        self.assertEqual(len(docs_a), 1)
        self.assertEqual(len(docs_b), 1)
        self.assertEqual(len(docs_all), 2)

        # Tenant-qualified chunk IDs never collide
        cids_a = eng._doc_chunk_ids[("tenant-alpha", "handbook-001")]
        cids_b = eng._doc_chunk_ids[("tenant-beta", "handbook-001")]
        self.assertTrue(all(cid.startswith("tenant-alpha::handbook-001::") for cid in cids_a))
        self.assertTrue(all(cid.startswith("tenant-beta::handbook-001::") for cid in cids_b))
        self.assertTrue(set(cids_a).isdisjoint(set(cids_b)))

        # Independent retrieval per tenant
        qa = eng.query(QueryRequest(query="What is the deploy window CODE_ALPHA_101?", tenant_id="tenant-alpha", acl_scopes=["engineering"]))
        qb = eng.query(QueryRequest(query="What is the deploy window CODE_BETA_202?", tenant_id="tenant-beta", acl_scopes=["engineering"]))
        self.assertFalse(qa.abstained)
        self.assertIn("Tuesday 03:00 UTC", qa.answer)
        self.assertNotIn("Friday 19:00 UTC", qa.answer)
        self.assertFalse(qb.abstained)
        self.assertIn("Friday 19:00 UTC", qb.answer)
        self.assertNotIn("Tuesday 03:00 UTC", qb.answer)

        # Update tenant-alpha in-place -> tenant-beta completely unaffected
        doc_a_v2 = DocumentEnvelope(
            doc_id="handbook-001",
            doc_family="handbook-family",
            source="wiki",
            tenant_id="tenant-alpha",
            acl_scopes=["engineering"],
            version="v2.0",
            effective_at="2026-05-01T00:00:00Z",
            raw_content="# Alpha Handbook\nAlpha deploy window is Wednesday 05:00 UTC (`CODE_ALPHA_101`).",
        )
        r_a2 = eng.compile_upsert(doc_a_v2)
        self.assertEqual(r_a2["status"], "upserted")
        qa2 = eng.query(QueryRequest(query="What is the deploy window CODE_ALPHA_101?", tenant_id="tenant-alpha", acl_scopes=["engineering"]))
        qb2 = eng.query(QueryRequest(query="What is the deploy window CODE_BETA_202?", tenant_id="tenant-beta", acl_scopes=["engineering"]))
        self.assertFalse(qa2.abstained)
        self.assertIn("Wednesday 05:00 UTC", qa2.answer)
        self.assertFalse(qb2.abstained)
        self.assertIn("Friday 19:00 UTC", qb2.answer)

        # Cold restart hydration on fresh KnowledgeEngine preserves BOTH tenants' identical doc_id
        eng_reboot = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore,
            graph_store=gstore,
            reference_time="2026-06-01T00:00:00Z",
        )
        hyd = eng_reboot.hydrate_from_stores()
        self.assertEqual(hyd["hydrated_docs"], 2)
        self.assertEqual(len(eng_reboot.list_documents(tenant_id="tenant-alpha")), 1)
        self.assertEqual(len(eng_reboot.list_documents(tenant_id="tenant-beta")), 1)

        qa_boot = eng_reboot.query(QueryRequest(query="deploy window CODE_ALPHA_101", tenant_id="tenant-alpha", acl_scopes=["engineering"]))
        qb_boot = eng_reboot.query(QueryRequest(query="deploy window CODE_BETA_202", tenant_id="tenant-beta", acl_scopes=["engineering"]))
        self.assertFalse(qa_boot.abstained)
        self.assertIn("Wednesday 05:00 UTC", qa_boot.answer)
        self.assertFalse(qb_boot.abstained)
        self.assertIn("Friday 19:00 UTC", qb_boot.answer)

        # Delete tenant-alpha's doc -> tenant-beta MUST remain intact across BM25, Vector, Graph, and Hydration
        del_res = eng_reboot.delete_document("handbook-001", tenant_id="tenant-alpha")
        self.assertEqual(del_res["status"], "deleted")
        self.assertEqual(len(eng_reboot.list_documents(tenant_id="tenant-alpha")), 0)
        self.assertEqual(len(eng_reboot.list_documents(tenant_id="tenant-beta")), 1)

        qa_after = eng_reboot.query(QueryRequest(query="CODE_ALPHA_101", tenant_id="tenant-alpha", acl_scopes=["engineering"]))
        qb_after = eng_reboot.query(QueryRequest(query="deploy window CODE_BETA_202", tenant_id="tenant-beta", acl_scopes=["engineering"]))
        self.assertTrue(qa_after.abstained)
        self.assertFalse(qb_after.abstained)
        self.assertIn("Friday 19:00 UTC", qb_after.answer)

        # Second cold restart confirms tenant-alpha is gone and tenant-beta survives
        eng_reboot2 = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore,
            graph_store=gstore,
            reference_time="2026-06-01T00:00:00Z",
        )
        hyd2 = eng_reboot2.hydrate_from_stores()
        self.assertEqual(hyd2["hydrated_docs"], 1)
        self.assertEqual(len(eng_reboot2.list_documents(tenant_id="tenant-beta")), 1)

    def test_cross_tenant_same_doc_id_isolation_in_memory(self) -> None:
        self._run_cross_tenant_same_doc_id_scenario(use_prod_fakes=False)

    def test_cross_tenant_same_doc_id_isolation_milvus_neo4j_fakes(self) -> None:
        self._run_cross_tenant_same_doc_id_scenario(use_prod_fakes=True)

    def test_hydrate_legacy_bare_chunk_ids_backward_compatible(self) -> None:
        embedder = DeterministicDenseEmbedder()
        vstore = InMemoryVectorStore(embedder)
        gstore = InMemoryGraphStore()

        # Simulate pre-Phase4A persisted chunk using bare chunk_id "<doc_id>::000"
        legacy_chunk = CompiledChunk(
            chunk_id="legacy-doc::000",
            doc_id="legacy-doc",
            doc_family="legacy-doc",
            tenant_id="acme-corp",
            kb_id="default",
            acl_scopes=["engineering"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            content_hash="legacyhash123",
            section_path="Legacy",
            chunk_type="text",
            text="Legacy recovery token `ERR_LEG_77` requires manual signoff.",
            source="confluence",
        )
        vstore.upsert_chunks([legacy_chunk])

        eng = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore,
            graph_store=gstore,
            reference_time="2026-06-01T00:00:00Z",
        )
        hyd = eng.hydrate_from_stores()
        self.assertEqual(hyd["hydrated_docs"], 1)
        self.assertEqual(hyd["hydrated_chunks"], 1)
        q = eng.query(QueryRequest(query="ERR_LEG_77", tenant_id="acme-corp", acl_scopes=["engineering"]))
        self.assertFalse(q.abstained)
        self.assertIn("ERR_LEG_77", q.answer)

    # --- [P0-3] Fault injection: commit memory/dedup only after all stores succeed ---

    def test_fault_injection_vector_store_first_write_failure_and_retry(self) -> None:
        vstore = FaultInjectingVectorStore()
        gstore = InMemoryGraphStore()
        eng = KnowledgeEngine(vector_store=vstore, graph_store=gstore, reference_time="2026-06-01T00:00:00Z")

        doc = DocumentEnvelope(
            doc_id="fault-vec-doc",
            doc_family="fault-vec-doc",
            source="wiki",
            tenant_id="acme",
            acl_scopes=["engineering"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# Fault Vec\nError `ERR_VEC_501` requires retry.",
        )

        vstore.fail_on_call_numbers.add(1)
        with self.assertRaises(RuntimeError):
            eng.compile_upsert(doc)

        # Must NOT pollute memory/dedup/BM25/vector/graph on failure
        self.assertEqual(len(eng.list_documents(tenant_id="acme")), 0)
        self.assertEqual(len(vstore.list_all_chunks()), 0)
        self.assertEqual(gstore.stats(tenant_id="acme")["chunk_entity_links"], 0)
        self.assertTrue(
            eng.query(QueryRequest(query="ERR_VEC_501", tenant_id="acme", acl_scopes=["engineering"])).abstained
        )

        # Retry MUST execute full upsert (NOT return unchanged!) and achieve 100% consistency
        res = eng.compile_upsert(doc)
        self.assertEqual(res["status"], "upserted")
        self.assertEqual(len(eng.list_documents(tenant_id="acme")), 1)
        self.assertEqual(len(vstore.list_all_chunks()), 1)
        self.assertGreater(gstore.stats(tenant_id="acme")["chunk_entity_links"], 0)
        q = eng.query(QueryRequest(query="ERR_VEC_501", tenant_id="acme", acl_scopes=["engineering"]))
        self.assertFalse(q.abstained)
        self.assertIn("ERR_VEC_501", q.answer)

        # Cold restart hydration matches live engine
        eng_boot = KnowledgeEngine(vector_store=vstore, graph_store=gstore, reference_time="2026-06-01T00:00:00Z")
        hyd = eng_boot.hydrate_from_stores()
        self.assertEqual(hyd["hydrated_docs"], 1)
        self.assertEqual(hyd["hydrated_chunks"], 1)

    def test_fault_injection_graph_store_first_write_failure_and_retry(self) -> None:
        vstore = FaultInjectingVectorStore()
        gstore = FaultInjectingGraphStore()
        eng = KnowledgeEngine(vector_store=vstore, graph_store=gstore, reference_time="2026-06-01T00:00:00Z")

        doc = DocumentEnvelope(
            doc_id="fault-graph-doc",
            doc_family="fault-graph-doc",
            source="wiki",
            tenant_id="acme",
            acl_scopes=["engineering"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# Fault Graph\nDepends-On: TokenVault\nCode `ERR_GRP_502`.",
        )

        gstore.fail_next_entity_write = True
        with self.assertRaises(RuntimeError):
            eng.compile_upsert(doc)

        # Memory & vector store must remain untouched
        self.assertEqual(len(eng.list_documents(tenant_id="acme")), 0)
        self.assertEqual(len(vstore.list_all_chunks()), 0)

        # Retry succeeds (not unchanged) and all indexes match
        res = eng.compile_upsert(doc)
        self.assertEqual(res["status"], "upserted")
        self.assertEqual(len(eng.list_documents(tenant_id="acme")), 1)
        self.assertEqual(len(vstore.list_all_chunks()), 1)
        self.assertGreater(gstore.stats(tenant_id="acme")["edges"], 0)

        eng_boot = KnowledgeEngine(vector_store=vstore, graph_store=gstore, reference_time="2026-06-01T00:00:00Z")
        hyd = eng_boot.hydrate_from_stores()
        self.assertEqual(hyd["hydrated_docs"], 1)

    def test_fault_injection_sibling_governance_update_failure_and_retry(self) -> None:
        vstore = FaultInjectingVectorStore()
        gstore = InMemoryGraphStore()
        eng = KnowledgeEngine(vector_store=vstore, graph_store=gstore, reference_time="2026-06-01T00:00:00Z")

        v1 = DocumentEnvelope(
            doc_id="pol-sib-v1",
            doc_family="pol-sib",
            source="policy",
            tenant_id="acme",
            acl_scopes=["engineering"],
            version="v1.0",
            effective_at="2025-01-01T00:00:00Z",
            raw_content="# Retention v1\nAudit logs kept 90 days.",
        )
        v2 = DocumentEnvelope(
            doc_id="pol-sib-v2",
            doc_family="pol-sib",
            source="policy",
            tenant_id="acme",
            acl_scopes=["engineering"],
            version="v2.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# Retention v2\nAudit logs kept 365 days.",
        )

        # Call #1: v1 succeeds
        self.assertEqual(eng.compile_upsert(v1)["status"], "upserted")
        self.assertEqual(vstore.upsert_calls, 1)

        # Call #2: v2 chunks write succeeds; Call #3: sibling v1 governance re-upsert FAILS!
        vstore.fail_on_call_numbers.add(3)
        with self.assertRaises(RuntimeError):
            eng.compile_upsert(v2)

        # v2 must NOT be committed in memory/dedup, and v1 must STILL be active in memory & vector store
        docs = {d["doc_id"]: d for d in eng.list_documents(tenant_id="acme")}
        self.assertNotIn("pol-sib-v2", docs)
        self.assertEqual(docs["pol-sib-v1"]["lifecycle_status"], "active")
        stored_by_doc = {c.doc_id: c.lifecycle_status for c in vstore.list_all_chunks()}
        self.assertNotIn("pol-sib-v2", stored_by_doc)
        self.assertEqual(stored_by_doc["pol-sib-v1"], "active")

        # Retry v2 -> MUST succeed (not unchanged!) and deprecate v1 in memory, vector store, and hydration
        res = eng.compile_upsert(v2)
        self.assertEqual(res["status"], "upserted")
        docs_after = {d["doc_id"]: d for d in eng.list_documents(tenant_id="acme")}
        self.assertEqual(docs_after["pol-sib-v2"]["lifecycle_status"], "active")
        self.assertEqual(docs_after["pol-sib-v1"]["lifecycle_status"], "deprecated")

        stored_after = {c.doc_id: c.lifecycle_status for c in vstore.list_all_chunks()}
        self.assertEqual(stored_after["pol-sib-v2"], "active")
        self.assertEqual(stored_after["pol-sib-v1"], "deprecated")

        eng_boot = KnowledgeEngine(vector_store=vstore, graph_store=gstore, reference_time="2026-06-01T00:00:00Z")
        eng_boot.hydrate_from_stores()
        boot_docs = {d["doc_id"]: d for d in eng_boot.list_documents(tenant_id="acme")}
        self.assertEqual(boot_docs["pol-sib-v2"]["lifecycle_status"], "active")
        self.assertEqual(boot_docs["pol-sib-v1"]["lifecycle_status"], "deprecated")

    def test_memory_and_skill_engines_do_not_commit_on_store_failure(self) -> None:
        mv = FaultInjectingMemoryVectorStore()
        mem_eng = MemoryEngine(vector_store=mv, graph_store=InMemoryGraphStore())
        mv.fail_once = True
        payload = {
            "tenant_id": "acme",
            "user_id": "alice",
            "memory_type": "profile",
            "memory_key": "pref_lang",
            "content": "Prefer concise Chinese responses.",
        }
        with self.assertRaises(RuntimeError):
            mem_eng.write_memory(payload)
        self.assertEqual(len(mem_eng.list_memories(tenant_id="acme", user_id="alice")), 0)
        res = mem_eng.write_memory(payload)
        self.assertEqual(res["status"], "created")
        self.assertFalse(res["deduplicated"])

        sv = FaultInjectingSkillVectorStore()
        skill_eng = SkillEngine(vector_store=sv, graph_store=InMemoryGraphStore())
        sv.fail_once = True
        skill_payload = {
            "tenant_id": "acme",
            "skill_id": "incident-triage",
            "name": "Incident Triage",
            "description": "Triage SEV1 incidents",
            "triggers": ["sev1"],
            "instructions": "Page on-call SRE.",
            "acl_scopes": ["engineering"],
        }
        with self.assertRaises(RuntimeError):
            skill_eng.register_skill(skill_payload)
        self.assertEqual(len(skill_eng.list_skills(tenant_id="acme")), 0)
        sres = skill_eng.register_skill(skill_payload)
        self.assertEqual(sres["status"], "created")
        self.assertFalse(sres["deduplicated"])

    # --- [P1-1] Metadata hash sensitivity & query-time dynamic expiration ---

    def test_envelope_hash_changes_on_metadata_mutations(self) -> None:
        base = DocumentEnvelope(
            doc_id="pol-hash",
            doc_family="fam-1",
            source="policy-portal",
            tenant_id="acme",
            kb_id="default",
            acl_scopes=["engineering"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            expires_at="2026-12-31T00:00:00Z",
            raw_content="# Policy\nKeep audit logs.",
            metadata={"title": "Policy A", "policy_topic": "retention", "policy_value": "365 days"},
        )
        variants = [
            {"expires_at": "2026-05-01T00:00:00Z"},
            {"expires_at": None},
            {"effective_at": "2026-02-01T00:00:00Z"},
            {"kb_id": "custom-kb"},
            {"doc_family": "fam-2"},
            {"source": "upload"},
            {"metadata": {"title": "Policy B", "policy_topic": "retention", "policy_value": "365 days"}},
            {"metadata": {"title": "Policy A", "policy_topic": "other", "policy_value": "365 days"}},
            {"metadata": {"title": "Policy A", "policy_topic": "retention", "policy_value": "180 days"}},
        ]
        for patch in variants:
            data = base.to_dict()
            data["content_hash"] = ""
            data.update(patch)
            mutated = DocumentEnvelope.from_dict(data)
            self.assertNotEqual(mutated.content_hash, base.content_hash, f"Hash did not change for {patch}")

        # Verify explicit helper matches envelope hash
        direct = compute_envelope_hash(
            raw_content=base.raw_content,
            version=base.version,
            acl_scopes=base.acl_scopes,
            kb_id=base.kb_id,
            doc_family=base.doc_family,
            doc_id=base.doc_id,
            source=base.source,
            source_format=base.source_format,
            effective_at=base.effective_at,
            expires_at=base.expires_at,
            metadata=base.metadata,
        )
        self.assertEqual(direct, base.content_hash)

    def test_query_time_live_expiration_without_rewrite(self) -> None:
        # Test both InMemoryVectorStore and MilvusVectorStore (with FakeMilvusClient)
        for use_milvus in (False, True):
            embedder = DeterministicDenseEmbedder()
            if use_milvus:
                vstore = MilvusVectorStore(
                    uri="http://fake:19530",
                    collection_name="phase4a_exp",
                    embedder=embedder,
                    client=FakeMilvusClient(),
                    connect_retries=1,
                    connect_backoff_sec=0.0,
                )
            else:
                vstore = InMemoryVectorStore(embedder)

            eng = KnowledgeEngine(
                embedder=embedder,
                vector_store=vstore,
                graph_store=InMemoryGraphStore(),
                reference_time="2026-06-01T00:00:00Z",
            )
            waiver = DocumentEnvelope(
                doc_id="waiver-exp-1",
                doc_family="waiver-exp-1",
                source="policy-portal",
                tenant_id="acme",
                acl_scopes=["engineering"],
                version="v1.0",
                effective_at="2026-01-01T00:00:00Z",
                expires_at="2026-06-15T00:00:00Z",
                raw_content="# Temp Waiver\nException code `ERR_EXP_303` allows temporary TLS 1.2 bypass.",
            )
            eng.compile_upsert(waiver)

            # Before expiration: retrievable and active
            q_before = eng.query(QueryRequest(query="ERR_EXP_303", tenant_id="acme", acl_scopes=["engineering"]))
            self.assertFalse(q_before.abstained, f"Expected active doc before expiry (milvus={use_milvus})")
            self.assertIn("ERR_EXP_303", q_before.answer)

            # Advance clock to/past expires_at WITHOUT rewriting the document
            eng.governance.reference_time = parse_iso_dt("2026-06-15T00:00:00Z")
            q_at_exp = eng.query(QueryRequest(query="ERR_EXP_303", tenant_id="acme", acl_scopes=["engineering"]))
            self.assertTrue(q_at_exp.abstained, f"Expected expired doc blocked at exact expires_at (milvus={use_milvus})")
            self.assertEqual(len(q_at_exp.retrieved_chunks), 0)

            eng.governance.reference_time = parse_iso_dt("2026-06-16T00:00:00Z")
            q_after = eng.query(QueryRequest(query="ERR_EXP_303", tenant_id="acme", acl_scopes=["engineering"]))
            self.assertTrue(q_after.abstained, f"Expected expired doc blocked after expiry (milvus={use_milvus})")
            self.assertEqual(eng.list_documents(tenant_id="acme")[0]["lifecycle_status"], "expired")

            # Historical inspection with include_deprecated=True still works
            q_hist = eng.query(
                QueryRequest(query="ERR_EXP_303", tenant_id="acme", acl_scopes=["engineering"], include_deprecated=True)
            )
            self.assertFalse(q_hist.abstained)
            self.assertIn("ERR_EXP_303", q_hist.answer)

    def test_real_system_clock_default_when_reference_time_omitted(self) -> None:
        eng = KnowledgeEngine()  # No fixed reference_time -> real UTC clock
        now = datetime.now(timezone.utc)
        past = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        future = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

        eng.compile_upsert(
            DocumentEnvelope(
                doc_id="past-doc",
                doc_family="past-doc",
                source="policy",
                tenant_id="acme",
                acl_scopes=["engineering"],
                version="v1.0",
                effective_at="2020-01-01T00:00:00Z",
                expires_at=past,
                raw_content="# Past\nExpired token `ERR_PAST_111`.",
            )
        )
        eng.compile_upsert(
            DocumentEnvelope(
                doc_id="future-doc",
                doc_family="future-doc",
                source="policy",
                tenant_id="acme",
                acl_scopes=["engineering"],
                version="v1.0",
                effective_at="2020-01-01T00:00:00Z",
                expires_at=future,
                raw_content="# Future\nActive token `ERR_FUT_222`.",
            )
        )

        self.assertTrue(eng.query(QueryRequest(query="ERR_PAST_111", tenant_id="acme", acl_scopes=["engineering"])).abstained)
        q_fut = eng.query(QueryRequest(query="ERR_FUT_222", tenant_id="acme", acl_scopes=["engineering"]))
        self.assertFalse(q_fut.abstained)
        self.assertIn("ERR_FUT_222", q_fut.answer)


if __name__ == "__main__":
    unittest.main()
