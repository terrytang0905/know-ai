"""Phase 3C tests: SKILL.md parser, ACL-gated Skill Router, dedicated Milvus/Neo4j hydration, ContextAssembler & benchmark."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import unittest
from urllib import error as urlerror, request as urlrequest

from know_ai.compiler.neo4j_store import Neo4jGraphStore
from know_ai.context import estimate_tokens
from know_ai.engine import KnowledgeEngine
from know_ai.eval.corpus_loader import default_repo_root
from know_ai.eval.run_skill_eval import run_skill_evaluation
from know_ai.memory import MilvusMemoryVectorStore
from know_ai.models import DocumentEnvelope
from know_ai.retrieval.milvus_store import MilvusVectorStore
from know_ai.retrieval.vector import DeterministicDenseEmbedder
from know_ai.server import create_http_server
from know_ai.skills import MilvusSkillVectorStore, parse_skill_markdown
from tests.test_production_adapters import FakeMilvusClient, FakeNeo4jDriver


_HSM_SKILL_MD = """---
skill_id: hsm-incident-triage
name: HSM Incident Triage
description: Triage checklist for HSMCluster quorum and TokenVault key ceremonies.
version: 1.0.0
triggers:
  - hsm quorum
  - hardware security module
  - 硬件安全模块
tags: [hsm, sre, security]
acl_scopes: [engineering, security]
---
## HSM Triage Steps
1. Verify OrderGateway -> TokenVault -> HSMCluster health.
2. Page 3-of-5 quorum officers before recovery ceremony.
"""

_EXEC_SKILL_MD = """---
skill_id: ma-deal-review
name: Executive M&A Deal Review
description: Confidential board briefing rubric for Project Horizon valuation.
version: 1.0.0
triggers:
  - project horizon
  - m&a deal review
tags: [executive, ma]
acl_scopes: [exec-confidential]
---
## Board Valuation Checklist
1. Confirm $145M enterprise value and closing conditions.
"""


class Phase3CSkillsAndContextTests(unittest.TestCase):
    def test_skill_markdown_parser_and_validation(self) -> None:
        parsed = parse_skill_markdown(_HSM_SKILL_MD)
        self.assertEqual(parsed["skill_id"], "hsm-incident-triage")
        self.assertEqual(parsed["name"], "HSM Incident Triage")
        self.assertIn("hsm quorum", parsed["triggers"])
        self.assertEqual(parsed["acl_scopes"], ["engineering", "security"])
        self.assertIn("OrderGateway -> TokenVault", parsed["instructions"])

        # Missing frontmatter, missing name, or empty body must fail with ValueError
        with self.assertRaises(ValueError):
            parse_skill_markdown("# No frontmatter\nSome instructions")
        with self.assertRaises(ValueError):
            parse_skill_markdown("---\nname: MissingDesc\n---\nInstructions")
        with self.assertRaises(ValueError):
            parse_skill_markdown("---\nname: EmptyBody\ndescription: Has desc\n---\n   ")

    def test_milvus_neo4j_skill_isolation_hydration_acl_and_context_budget(self) -> None:
        fake_milvus = FakeMilvusClient()
        fake_neo4j = FakeNeo4jDriver()
        embedder = DeterministicDenseEmbedder()

        vstore1 = MilvusVectorStore(uri="http://fake:19530", collection_name="knowai_chunks", embedder=embedder, client=fake_milvus, connect_retries=1)
        mstore1 = MilvusMemoryVectorStore(uri="http://fake:19530", collection_name="knowai_memories", embedder=embedder, client=fake_milvus, connect_retries=1)
        sstore1 = MilvusSkillVectorStore(uri="http://fake:19530", collection_name="knowai_skills", embedder=embedder, client=fake_milvus, connect_retries=1)
        gstore1 = Neo4jGraphStore(uri="bolt://fake:7687", driver=fake_neo4j, connect_retries=1)

        eng1 = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore1,
            memory_vector_store=mstore1,
            skill_vector_store=sstore1,
            graph_store=gstore1,
            reference_time="2026-06-01T00:00:00Z",
        )
        eng1.compile_upsert(
            DocumentEnvelope(
                doc_id="arch-hsm",
                doc_family="arch-hsm",
                source="wiki",
                tenant_id="acme-corp",
                acl_scopes=["engineering", "security"],
                version="v3.0",
                effective_at="2026-01-01T00:00:00Z",
                raw_content="# HSMCluster Quorum Incident Triage\nHSMCluster requires a 3-of-5 dual-custody HSM quorum ceremony during any HSM quorum incident triage.",
            )
        )
        eng1.memory_engine.write_memory(
            {
                "tenant_id": "acme-corp",
                "user_id": "engineering@acme-corp",
                "memory_type": "profile",
                "memory_key": "report_tz",
                "content": "Prefer Asia/Shanghai timezone for HSM triage summaries.",
                "importance": 0.9,
            }
        )
        eng1.memory_engine.write_memory(
            {
                "tenant_id": "acme-corp",
                "user_id": "executive@acme-corp",
                "memory_type": "semantic",
                "content": "Top secret executive memo: $145M acquisition target.",
                "importance": 0.95,
            }
        )

        # Register 2 SKILL.md skills + verify idempotent repeat dedup
        r1 = eng1.skill_engine.register_skill({"tenant_id": "acme-corp", "skill_markdown": _HSM_SKILL_MD})
        self.assertEqual(r1["status"], "created")
        self.assertFalse(r1["deduplicated"])
        r1_dup = eng1.skill_engine.register_skill({"tenant_id": "acme-corp", "skill_markdown": _HSM_SKILL_MD})
        self.assertTrue(r1_dup["deduplicated"])
        eng1.skill_engine.register_skill({"tenant_id": "acme-corp", "skill_markdown": _EXEC_SKILL_MD})

        # Verify strict namespace separation across all 3 Milvus collections + Neo4j :Skill
        self.assertEqual(len(fake_milvus.rows["knowai_chunks"]), 1)
        self.assertEqual(len(fake_milvus.rows["knowai_memories"]), 2)
        self.assertEqual(len(fake_milvus.rows["knowai_skills"]), 2)
        self.assertEqual(len(fake_neo4j.skills), 2)

        # Cold restart hydration
        vstore2 = MilvusVectorStore(uri="http://fake:19530", collection_name="knowai_chunks", embedder=embedder, client=fake_milvus, connect_retries=1)
        mstore2 = MilvusMemoryVectorStore(uri="http://fake:19530", collection_name="knowai_memories", embedder=embedder, client=fake_milvus, connect_retries=1)
        sstore2 = MilvusSkillVectorStore(uri="http://fake:19530", collection_name="knowai_skills", embedder=embedder, client=fake_milvus, connect_retries=1)
        gstore2 = Neo4jGraphStore(uri="bolt://fake:7687", driver=fake_neo4j, connect_retries=1)
        eng2 = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore2,
            memory_vector_store=mstore2,
            skill_vector_store=sstore2,
            graph_store=gstore2,
            reference_time="2026-06-01T00:00:00Z",
        )
        hyd = eng2.hydrate_from_stores()
        self.assertEqual(hyd["hydrated_docs"], 1)
        self.assertEqual(hyd["hydrated_memories"], 2)
        self.assertEqual(hyd["hydrated_skills"], 2)

        # Routing: engineering matches HSM skill, NEVER receives executive M&A skill, wildcard "*" blocked, unrelated abstains
        rt_ok = eng2.skill_engine.route_skills(
            query="How do we triage an HSM quorum alert?",
            tenant_id="acme-corp",
            acl_scopes=["engineering"],
        )
        self.assertFalse(rt_ok["abstained"])
        self.assertEqual(rt_ok["matched_skills"][0]["skill_id"], "hsm-incident-triage")

        rt_forb = eng2.skill_engine.route_skills(
            query="Project Horizon M&A deal review",
            tenant_id="acme-corp",
            acl_scopes=["engineering", "*"],
        )
        self.assertNotIn("ma-deal-review", [s["skill_id"] for s in rt_forb["matched_skills"]])

        rt_wild = eng2.skill_engine.route_skills(
            query="HSM quorum alert",
            tenant_id="acme-corp",
            acl_scopes=["*"],
        )
        self.assertTrue(rt_wild["abstained"])

        rt_oos = eng2.skill_engine.route_skills(
            query="What is the cafeteria pasta recipe tomorrow?",
            tenant_id="acme-corp",
            acl_scopes=["engineering", "public"],
        )
        self.assertTrue(rt_oos["abstained"])
        self.assertEqual(rt_oos["matched_skills"], [])

        # Unified ContextAssembler: combines all 3 pillars & strictly enforces tight token_budget!
        bundle_full = eng2.context_assembler.assemble(
            query="What HSM quorum applies and how do we triage an HSM quorum incident?",
            tenant_id="acme-corp",
            user_id="engineering@acme-corp",
            acl_scopes=["engineering", "public"],
            token_budget=1200,
        )
        self.assertFalse(bundle_full["knowledge"]["abstained"])
        self.assertGreaterEqual(len(bundle_full["memories"]), 1)
        self.assertEqual(bundle_full["skills"]["matched_skills"][0]["skill_id"], "hsm-incident-triage")
        self.assertNotIn("$145M", bundle_full["compiled_prompt_context"])
        self.assertLessEqual(bundle_full["token_usage"]["total"], 1200)
        self.assertLessEqual(estimate_tokens(bundle_full["compiled_prompt_context"]), 1200)

        bundle_tight = eng2.context_assembler.assemble(
            query="What HSM quorum applies and how do we triage an HSM quorum incident?",
            tenant_id="acme-corp",
            user_id="engineering@acme-corp",
            acl_scopes=["engineering", "public"],
            token_budget=100,
        )
        self.assertTrue(bundle_tight["token_usage"]["truncated"])
        self.assertLessEqual(bundle_tight["token_usage"]["total"], 100)
        self.assertLessEqual(estimate_tokens(bundle_tight["compiled_prompt_context"]), 100)

        # Delete skill cleans up Milvus & Neo4j without touching KB or memories
        d = eng2.skill_engine.delete_skill(tenant_id="acme-corp", skill_id="ma-deal-review")
        self.assertEqual(d["status"], "deleted")
        self.assertEqual(len(fake_milvus.rows["knowai_skills"]), 1)
        self.assertEqual(len(fake_milvus.rows["knowai_chunks"]), 1)
        self.assertEqual(len(fake_milvus.rows["knowai_memories"]), 2)

    def test_internal_http_skill_and_context_endpoints_plus_benchmark(self) -> None:
        eng = KnowledgeEngine(reference_time="2026-06-01T00:00:00Z")
        srv = create_http_server(eng, host="127.0.0.1", port=0)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        base = f"http://127.0.0.1:{port}"

        def req_json(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
            data = json.dumps(body).encode("utf-8") if body is not None else None
            r = urlrequest.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
            try:
                with urlrequest.urlopen(r, timeout=5.0) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urlerror.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        try:
            c, reg = req_json("POST", "/internal/skills", {"tenant_id": "acme-corp", "skill_markdown": _HSM_SKILL_MD})
            self.assertEqual(c, 200)
            self.assertEqual(reg["skill"]["skill_id"], "hsm-incident-triage")

            c, lst = req_json("GET", "/internal/skills?tenant_id=acme-corp&acl_scopes=engineering")
            self.assertEqual(c, 200)
            self.assertEqual(len(lst["skills"]), 1)

            c, rt = req_json("POST", "/internal/skills/route", {"tenant_id": "acme-corp", "acl_scopes": ["engineering"], "query": "HSM quorum alert"})
            self.assertEqual(c, 200)
            self.assertFalse(rt["abstained"])

            c, ctx = req_json(
                "POST",
                "/internal/context/assemble",
                {
                    "tenant_id": "acme-corp",
                    "user_id": "engineering@acme-corp",
                    "acl_scopes": ["engineering"],
                    "query": "HSM quorum alert",
                    "token_budget": 500,
                },
            )
            self.assertEqual(c, 200)
            self.assertLessEqual(ctx["token_usage"]["total"], 500)

            c, dl = req_json("DELETE", "/internal/skills/hsm-incident-triage?tenant_id=acme-corp")
            self.assertEqual(c, 200)
            self.assertEqual(dl["status"], "deleted")
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)

        # Verify skill_eval_v1 benchmark meets strict quality bars
        dataset_path = Path(default_repo_root()) / "data" / "skill_eval_v1.json"
        report = run_skill_evaluation(dataset_path)
        m = report["metrics"]
        self.assertGreaterEqual(m["skill_top1_routing_accuracy"], 0.9)
        self.assertGreaterEqual(m["skill_top3_routing_accuracy"], 0.95)
        self.assertEqual(m["out_of_scope_abstention_accuracy"], 1.0)
        self.assertEqual(m["unauthorized_acl_skill_leak_rate"], 0.0)
        self.assertEqual(m["repeat_registration_duplicate_rate"], 0.0)
        self.assertEqual(m["context_token_budget_compliance"], 1.0)
        self.assertEqual(m["context_isolation_leak_count"], 0)


if __name__ == "__main__":
    unittest.main()
