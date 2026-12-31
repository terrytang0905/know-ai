"""Phase 3B tests: Layered Agent Memory Engine, Milvus/Neo4j namespace isolation, cold-restart hydration, HTTP APIs & benchmark."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
import unittest
from urllib import error as urlerror, request as urlrequest

from know_ai.compiler.neo4j_store import Neo4jGraphStore
from know_ai.engine import KnowledgeEngine
from know_ai.eval.corpus_loader import default_repo_root
from know_ai.eval.run_memory_eval import run_memory_evaluation
from know_ai.memory import MemoryEngine, MilvusMemoryVectorStore
from know_ai.models import DocumentEnvelope
from know_ai.retrieval.milvus_store import MilvusVectorStore
from know_ai.retrieval.vector import DeterministicDenseEmbedder
from know_ai.server import create_http_server
from tests.test_production_adapters import FakeMilvusClient, FakeNeo4jDriver


class Phase3BMemoryTests(unittest.TestCase):
    def test_dedup_superseding_ttl_consolidation_forgetting_and_isolation(self) -> None:
        clock = [datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)]
        mem_engine = MemoryEngine(now_fn=lambda: clock[0])

        # 1. Write preference v1, repeat write deduplicates
        r1 = mem_engine.write_memory(
            {
                "tenant_id": "acme-corp",
                "user_id": "engineering@acme-corp",
                "memory_type": "profile",
                "memory_key": "report_tz",
                "content": "Prefer UTC timezone for reports",
                "importance": 0.7,
            }
        )
        self.assertEqual(r1["status"], "created")
        self.assertFalse(r1["deduplicated"])
        v1_id = r1["memory"]["memory_id"]

        r1_dup = mem_engine.write_memory(
            {
                "tenant_id": "acme-corp",
                "user_id": "engineering@acme-corp",
                "memory_type": "profile",
                "memory_key": "report_tz",
                "content": "  Prefer   UTC timezone for reports  ",
                "importance": 0.7,
            }
        )
        self.assertTrue(r1_dup["deduplicated"])
        self.assertEqual(r1_dup["memory"]["memory_id"], v1_id)

        # 2. Supersede with v2 on same memory_key
        clock[0] += timedelta(hours=1)
        r2 = mem_engine.write_memory(
            {
                "tenant_id": "acme-corp",
                "user_id": "engineering@acme-corp",
                "memory_type": "profile",
                "memory_key": "report_tz",
                "content": "Prefer Asia/Shanghai timezone for reports",
                "importance": 0.9,
            }
        )
        self.assertEqual(r2["superseded_memory_ids"], [v1_id])
        v2_id = r2["memory"]["memory_id"]

        s_res = mem_engine.search_memories(
            query="report timezone preference",
            tenant_id="acme-corp",
            user_id="engineering@acme-corp",
            top_k=5,
        )
        self.assertEqual([h["memory_id"] for h in s_res["hits"]], [v2_id])
        self.assertIn("Asia/Shanghai", s_res["hits"][0]["content"])
        for k in ("lexical_score", "vector_score", "recency_score", "importance_score", "final_score"):
            self.assertIn(k, s_res["hits"][0])

        # 3. Strict cross-user isolation: executive sees 0 of engineering's memories & cannot forget them
        s_exec = mem_engine.search_memories(
            query="Asia/Shanghai report timezone",
            tenant_id="acme-corp",
            user_id="executive@acme-corp",
        )
        self.assertEqual(s_exec["hits"], [])
        with self.assertRaises(PermissionError):
            mem_engine.forget_memory(
                tenant_id="acme-corp",
                user_id="executive@acme-corp",
                memory_id=v2_id,
            )

        # 4. TTL expiration & episodic session rollup consolidation (idempotent!)
        mem_engine.write_memory(
            {
                "tenant_id": "acme-corp",
                "user_id": "engineering@acme-corp",
                "memory_type": "episodic",
                "session_id": "sess-1",
                "content": "Temporary debug flag TMP_DBG_1 active",
                "ttl_seconds": 60,
            }
        )
        for i in range(3):
            mem_engine.write_memory(
                {
                    "tenant_id": "acme-corp",
                    "user_id": "engineering@acme-corp",
                    "memory_type": "episodic",
                    "session_id": "sess-rollup",
                    "content": f"Step {i + 1}: verified OrderGateway circuit breaker threshold.",
                }
            )

        clock[0] += timedelta(minutes=5)
        # Expired memory already excluded from search before consolidation
        s_exp = mem_engine.search_memories(
            query="TMP_DBG_1 temporary debug flag",
            tenant_id="acme-corp",
            user_id="engineering@acme-corp",
        )
        self.assertTrue(all("TMP_DBG_1" not in h["content"] for h in s_exp["hits"]))

        c1 = mem_engine.consolidate_memories(
            tenant_id="acme-corp",
            user_id="engineering@acme-corp",
            max_episodic_before_rollup=3,
        )
        self.assertEqual(c1["expired_count"], 1)
        self.assertEqual(c1["rolled_up_count"], 3)
        self.assertEqual(len(c1["created_summary_ids"]), 1)

        # Second consolidation is idempotent (0 new expirations, 0 new rollups)
        c2 = mem_engine.consolidate_memories(
            tenant_id="acme-corp",
            user_id="engineering@acme-corp",
            max_episodic_before_rollup=3,
        )
        self.assertEqual(c2["expired_count"], 0)
        self.assertEqual(c2["rolled_up_count"], 0)
        self.assertEqual(c2["created_summary_ids"], [])

        # 5. Explicit forgetting removes memory completely
        f_res = mem_engine.forget_memory(
            tenant_id="acme-corp",
            user_id="engineering@acme-corp",
            memory_id=v2_id,
        )
        self.assertEqual(f_res["status"], "forgotten")
        s_after = mem_engine.search_memories(
            query="Asia/Shanghai timezone",
            tenant_id="acme-corp",
            user_id="engineering@acme-corp",
            include_inactive=True,
        )
        self.assertNotIn(v2_id, [h["memory_id"] for h in s_after["hits"]])

    def test_dedicated_milvus_collection_neo4j_memory_and_cold_restart_hydration(self) -> None:
        fake_milvus = FakeMilvusClient()
        fake_neo4j = FakeNeo4jDriver()
        embedder = DeterministicDenseEmbedder()

        vstore1 = MilvusVectorStore(
            uri="http://fake:19530",
            collection_name="knowai_chunks",
            embedder=embedder,
            client=fake_milvus,
            connect_retries=1,
        )
        mstore1 = MilvusMemoryVectorStore(
            uri="http://fake:19530",
            collection_name="knowai_memories",
            embedder=embedder,
            client=fake_milvus,
            connect_retries=1,
        )
        gstore1 = Neo4jGraphStore(uri="bolt://fake:7687", driver=fake_neo4j, connect_retries=1)

        eng1 = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore1,
            memory_vector_store=mstore1,
            graph_store=gstore1,
            reference_time="2026-06-01T00:00:00Z",
        )

        # Upsert a KB doc into knowai_chunks and memories into knowai_memories
        eng1.compile_upsert(
            DocumentEnvelope(
                doc_id="pol-test-v1",
                doc_family="pol-test",
                source="portal",
                tenant_id="acme-corp",
                acl_scopes=["engineering"],
                version="v1.0",
                effective_at="2026-01-01T00:00:00Z",
                raw_content="# Retention\nLogs kept for 365 days.",
            )
        )
        r_v1 = eng1.memory_engine.write_memory(
            {
                "tenant_id": "acme-corp",
                "user_id": "engineering@acme-corp",
                "memory_type": "profile",
                "memory_key": "report_tz",
                "content": "Report timezone UTC",
            }
        )
        r_v2 = eng1.memory_engine.write_memory(
            {
                "tenant_id": "acme-corp",
                "user_id": "engineering@acme-corp",
                "memory_type": "profile",
                "memory_key": "report_tz",
                "content": "Report timezone Asia/Shanghai",
                "importance": 0.9,
            }
        )
        v1_id = r_v1["memory"]["memory_id"]
        v2_id = r_v2["memory"]["memory_id"]

        # Verify strict namespace separation between knowai_chunks and knowai_memories!
        self.assertEqual(len(fake_milvus.rows["knowai_chunks"]), 1)
        self.assertEqual(len(fake_milvus.rows["knowai_memories"]), 2)
        self.assertEqual(len(fake_neo4j.memories), 2)
        self.assertEqual(len(fake_neo4j.memory_supersedes), 1)

        # Cold restart: completely fresh KnowledgeEngine wired to the same persistent Milvus + Neo4j
        vstore2 = MilvusVectorStore(
            uri="http://fake:19530",
            collection_name="knowai_chunks",
            embedder=embedder,
            client=fake_milvus,
            connect_retries=1,
        )
        mstore2 = MilvusMemoryVectorStore(
            uri="http://fake:19530",
            collection_name="knowai_memories",
            embedder=embedder,
            client=fake_milvus,
            connect_retries=1,
        )
        gstore2 = Neo4jGraphStore(uri="bolt://fake:7687", driver=fake_neo4j, connect_retries=1)
        eng2 = KnowledgeEngine(
            embedder=embedder,
            vector_store=vstore2,
            memory_vector_store=mstore2,
            graph_store=gstore2,
            reference_time="2026-06-01T00:00:00Z",
        )
        hyd = eng2.hydrate_from_stores()
        self.assertEqual(hyd["hydrated_docs"], 1)
        self.assertEqual(hyd["hydrated_memories"], 2)

        # Post-restart search returns v2 only (v1 stays superseded!)
        s_post = eng2.memory_engine.search_memories(
            query="report timezone",
            tenant_id="acme-corp",
            user_id="engineering@acme-corp",
        )
        self.assertEqual([h["memory_id"] for h in s_post["hits"]], [v2_id])
        self.assertNotIn(v1_id, [h["memory_id"] for h in s_post["hits"]])

        # Post-restart forget removes from both Milvus & Neo4j without affecting knowai_chunks
        eng2.memory_engine.forget_memory(
            tenant_id="acme-corp",
            user_id="engineering@acme-corp",
            memory_id=v2_id,
        )
        self.assertEqual(len(fake_milvus.rows["knowai_chunks"]), 1)
        self.assertEqual(len(fake_milvus.rows["knowai_memories"]), 1)

    def test_internal_http_memory_endpoints_and_benchmark_metrics(self) -> None:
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
            c, w = req_json(
                "POST",
                "/internal/memories",
                {
                    "tenant_id": "acme-corp",
                    "user_id": "engineering@acme-corp",
                    "memory_type": "profile",
                    "memory_key": "report_tz",
                    "content": "Prefer Asia/Shanghai",
                },
            )
            self.assertEqual(c, 200)
            mid = w["memory"]["memory_id"]

            c, lst = req_json("GET", "/internal/memories?tenant_id=acme-corp&user_id=engineering@acme-corp")
            self.assertEqual(c, 200)
            self.assertEqual(len(lst["memories"]), 1)

            c, srch = req_json(
                "POST",
                "/internal/memories/search",
                {"tenant_id": "acme-corp", "user_id": "engineering@acme-corp", "query": "Asia/Shanghai"},
            )
            self.assertEqual(c, 200)
            self.assertEqual(srch["hits"][0]["memory_id"], mid)

            # Wrong user delete -> 403
            c_forb, _ = req_json("DELETE", f"/internal/memories/{mid}?tenant_id=acme-corp&user_id=executive@acme-corp")
            self.assertEqual(c_forb, 403)

            c_cons, cons = req_json(
                "POST",
                "/internal/memories/consolidate",
                {"tenant_id": "acme-corp", "user_id": "engineering@acme-corp"},
            )
            self.assertEqual(c_cons, 200)
            self.assertEqual(cons["status"], "consolidated")

            c_del, d = req_json("DELETE", f"/internal/memories/{mid}?tenant_id=acme-corp&user_id=engineering@acme-corp")
            self.assertEqual(c_del, 200)
            self.assertEqual(d["status"], "forgotten")
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)

        # Verify memory_eval_v1 benchmark hits strict quality bars
        dataset_path = Path(default_repo_root()) / "data" / "memory_eval_v1.json"
        report = run_memory_evaluation(dataset_path)
        m = report["metrics"]
        self.assertEqual(m["cross_user_isolation_leak_rate"], 0.0)
        self.assertEqual(m["repeat_write_duplicate_rate"], 0.0)
        self.assertEqual(m["preference_superseding_accuracy"], 1.0)
        self.assertEqual(m["ttl_expiration_accuracy"], 1.0)
        self.assertEqual(m["explicit_forgetting_accuracy"], 1.0)
        self.assertGreaterEqual(m["retrieval_recall_at_3"], 0.9)
        self.assertGreaterEqual(m["retrieval_mrr_at_5"], 0.85)


if __name__ == "__main__":
    unittest.main()
