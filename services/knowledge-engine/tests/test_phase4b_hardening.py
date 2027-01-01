"""Phase 4B Staging security & concurrency hardening regression tests."""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import unittest
from urllib import error as urlerror
from urllib import request as urlrequest

from know_ai.compiler.neo4j_store import Neo4jGraphStore
from know_ai.engine import KnowledgeEngine
from know_ai.generation import AnswerSynthesizer
from know_ai.models import DocumentEnvelope, QueryRequest, RetrievedChunk
from know_ai.server import create_http_server


def _build_acl_test_engine() -> KnowledgeEngine:
    engine = KnowledgeEngine(reference_time="2026-06-01T00:00:00Z")
    engine.register_ontology(
        "acme-corp",
        [
            {"entity_id": "SupportDesk", "name": "SupportDesk", "entity_type": "Service", "aliases": ["客服台"]},
            {"entity_id": "ProjectHorizon", "name": "ProjectHorizon", "entity_type": "Project", "aliases": ["Horizon"]},
        ],
    )
    docs = [
        DocumentEnvelope(
            doc_id="pub-faq",
            doc_family="pub-faq",
            source="wiki",
            tenant_id="acme-corp",
            kb_id="default",
            acl_scopes=["public"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# Public FAQ\nSupportDesk handles standard customer tickets within 4 hours.",
            metadata={"primary_entity": "SupportDesk"},
        ),
        DocumentEnvelope(
            doc_id="sup-runbook",
            doc_family="sup-runbook",
            source="wiki",
            tenant_id="acme-corp",
            kb_id="default",
            acl_scopes=["support"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# Support Escalation\nEscalate P1 tickets via SupportDesk queue.",
            metadata={"primary_entity": "sup-runbook", "depends_on": ["SupportDesk"]},
        ),
        DocumentEnvelope(
            doc_id="sec-exec-ma-brief",
            doc_family="sec-exec-ma-brief",
            source="board-vault",
            tenant_id="acme-corp",
            kb_id="default",
            acl_scopes=["exec-confidential", "legal-restricted"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# Project Horizon\nConfidential acquisition price is $145M.",
            metadata={"primary_entity": "ProjectHorizon", "depends_on": ["HeliosAnalytics"]},
        ),
        DocumentEnvelope(
            doc_id="hr-comp-bands-2026",
            doc_family="hr-comp-bands-2026",
            source="hr-vault",
            tenant_id="acme-corp",
            kb_id="default",
            acl_scopes=["hr-compensation", "exec-confidential"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            raw_content="# HR Compensation Bands 2026\nExecutive equity ranges are restricted.",
            metadata={"primary_entity": "hr-comp-bands-2026"},
        ),
    ]
    for doc in docs:
        engine.compile_upsert(doc)
    return engine


class _SlowSynthesizer(AnswerSynthesizer):
    """Test synthesizer that sleeps 0.6s for slow queries to verify lock-free concurrency."""

    def __init__(self, delay_sec: float = 0.6) -> None:
        self.delay_sec = delay_sec
        self.slow_started = threading.Event()

    @property
    def is_llm(self) -> bool:
        return True

    @property
    def model_name(self) -> str:
        return "mock-slow-llm"

    def synthesize(
        self,
        req: QueryRequest,
        selected: list[RetrievedChunk],
        conflict_warnings: list[str],
    ) -> str:
        if "slow" in req.query.lower():
            self.slow_started.set()
            time.sleep(self.delay_sec)
        first = selected[0].chunk
        return f"Grounded answer from {first.doc_id} {first.citation_tag}"

    def backend_info(self) -> dict[str, str]:
        return {"backend": "openai-compatible", "model": self.model_name, "status": "ok"}


class TestPhase4BHardening(unittest.TestCase):
    def test_list_documents_and_overview_enforce_acl_and_block_wildcard(self) -> None:
        engine = _build_acl_test_engine()

        # Non-admin support user sees ONLY public/support docs and 0 confidential entities
        sup_docs = engine.list_documents(
            tenant_id="acme-corp",
            kb_id="default",
            acl_scopes=["public", "support"],
            enforce_acl=True,
        )
        sup_doc_ids = {d["doc_id"] for d in sup_docs}
        self.assertEqual(sup_doc_ids, {"pub-faq", "sup-runbook"})
        self.assertNotIn("sec-exec-ma-brief", sup_doc_ids)
        self.assertNotIn("hr-comp-bands-2026", sup_doc_ids)

        # Wildcard "*" must NEVER bypass ACL filtering
        wildcard_docs = engine.list_documents(
            tenant_id="acme-corp",
            kb_id="default",
            acl_scopes=["*"],
            enforce_acl=True,
        )
        self.assertEqual(wildcard_docs, [])

        # Overview for support excludes confidential documents AND ProjectHorizon graph entity
        sup_ov = engine.overview(
            tenant_id="acme-corp",
            acl_scopes=["public", "support"],
            enforce_acl=True,
        )
        self.assertEqual(sup_ov["corpus"]["documents"], 2)
        ov_doc_ids = {d["doc_id"] for d in sup_ov["corpus"]["document_list"]}
        self.assertEqual(ov_doc_ids, {"pub-faq", "sup-runbook"})
        ov_node_ids = {n["entity_id"] for n in sup_ov["graph"]["nodes"]}
        self.assertIn("SupportDesk", ov_node_ids)
        self.assertNotIn("ProjectHorizon", ov_node_ids)
        self.assertNotIn("HeliosAnalytics", ov_node_ids)
        self.assertNotIn("hr-comp-bands-2026", ov_node_ids)

        # Admin (enforce_acl=False) sees all 4 docs and ProjectHorizon
        admin_ov = engine.overview(tenant_id="acme-corp", enforce_acl=False)
        self.assertEqual(admin_ov["corpus"]["documents"], 4)
        admin_node_ids = {n["entity_id"] for n in admin_ov["graph"]["nodes"]}
        self.assertIn("ProjectHorizon", admin_node_ids)

    def test_neo4j_graph_store_allowed_doc_ids_filtering_short_circuit_and_params(self) -> None:
        recorded: list[tuple[str, dict]] = []

        class _FakeSession:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def run(self, query: str, params: dict | None = None):
                recorded.append((query, dict(params or {})))
                return []

        class _FakeDriver:
            def session(self, **kwargs):
                return _FakeSession()

            def verify_connectivity(self):
                return None

            def close(self):
                return None

        store = Neo4jGraphStore(uri="bolt://fake:7687", driver=_FakeDriver())
        # Empty allowed_doc_ids short-circuits cleanly with 0 leakage
        self.assertEqual(store.preview_graph(tenant_id="acme-corp", allowed_doc_ids=set()), {"nodes": [], "edges": []})
        self.assertEqual(
            store.stats(tenant_id="acme-corp", allowed_doc_ids=set()),
            {"entities": 0, "edges": 0, "chunk_entity_links": 0},
        )
        # Non-empty allowed_doc_ids passes Cypher parameter $allowed_doc_ids
        store.preview_graph(tenant_id="acme-corp", allowed_doc_ids={"pub-faq"})
        self.assertTrue(any("allowed_doc_ids" in p and p["allowed_doc_ids"] == ["pub-faq"] for _, p in recorded))

    def test_concurrent_queries_not_blocked_by_slow_generator(self) -> None:
        synth = _SlowSynthesizer(delay_sec=0.6)
        engine = KnowledgeEngine(synthesizer=synth, reference_time="2026-06-01T00:00:00Z")
        engine.compile_upsert(
            DocumentEnvelope(
                doc_id="pub-faq",
                doc_family="pub-faq",
                source="wiki",
                tenant_id="acme-corp",
                acl_scopes=["public"],
                version="v1.0",
                effective_at="2026-01-01T00:00:00Z",
                raw_content="# Support FAQ\nSupportDesk responds to standard and slow tickets within 4 hours.",
                metadata={"primary_entity": "SupportDesk"},
            )
        )

        slow_result: list[str] = []
        slow_err: list[Exception] = []

        def run_slow() -> None:
            try:
                resp = engine.query(
                    QueryRequest(
                        query="How fast does SupportDesk respond to slow tickets?",
                        tenant_id="acme-corp",
                        acl_scopes=["public"],
                    )
                )
                slow_result.append(resp.answer)
            except Exception as exc:  # pragma: no cover
                slow_err.append(exc)

        t_slow = threading.Thread(target=run_slow)
        t_slow.start()
        self.assertTrue(synth.slow_started.wait(timeout=2.0), "slow query did not enter synthesizer")

        # While the 0.6s slow generator is running, concurrent fast queries + metadata calls must NOT block
        t0 = time.perf_counter()
        fast_errors: list[Exception] = []

        def run_fast() -> None:
            try:
                r = engine.query(
                    QueryRequest(
                        query="How fast does SupportDesk respond to standard tickets?",
                        tenant_id="acme-corp",
                        acl_scopes=["public"],
                    )
                )
                assert not r.abstained
                docs = engine.list_documents(tenant_id="acme-corp", acl_scopes=["public"], enforce_acl=True)
                assert len(docs) == 1
                ov = engine.overview(tenant_id="acme-corp", acl_scopes=["public"], enforce_acl=True)
                assert ov["corpus"]["documents"] == 1
            except Exception as exc:  # pragma: no cover
                fast_errors.append(exc)

        threads = [threading.Thread(target=run_fast) for _ in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=2.0)
        elapsed_fast = time.perf_counter() - t0

        t_slow.join(timeout=3.0)
        self.assertEqual(slow_err, [])
        self.assertEqual(fast_errors, [])
        self.assertEqual(len(slow_result), 1)
        self.assertLess(
            elapsed_fast,
            0.35,
            f"Concurrent fast queries/overview were blocked by slow 0.6s generator (elapsed={elapsed_fast:.3f}s)",
        )

    def test_internal_auth_token_and_body_size_limit_and_acl_http_endpoints(self) -> None:
        engine = _build_acl_test_engine()
        secret = "phase4b-internal-auth-token-0123456789"
        server = create_http_server(
            engine,
            host="127.0.0.1",
            port=0,
            internal_auth_token=secret,
            max_request_body_bytes=512,
        )
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            # 1. /healthz exempt from X-Internal-Token
            with urlrequest.urlopen(f"{base}/healthz", timeout=5) as resp:
                self.assertEqual(resp.status, 200)

            # 2. /internal/documents without token -> 401
            with self.assertRaises(urlerror.HTTPError) as ctx_unauth:
                urlrequest.urlopen(f"{base}/internal/documents", timeout=5)
            self.assertEqual(ctx_unauth.exception.code, 401)

            # 3. Wrong X-Internal-Token -> 401
            bad_req = urlrequest.Request(
                f"{base}/internal/overview?tenant_id=acme-corp",
                headers={"X-Internal-Token": "wrong-token"},
            )
            with self.assertRaises(urlerror.HTTPError) as ctx_wrong:
                urlrequest.urlopen(bad_req, timeout=5)
            self.assertEqual(ctx_wrong.exception.code, 401)

            # 4. Valid X-Internal-Token + non-admin ACL filtering on KB documents & overview
            kb_req = urlrequest.Request(
                f"{base}/internal/kbs/default/documents?tenant_id=acme-corp&is_admin=false&acl_scopes=public,support",
                headers={"X-Internal-Token": secret},
            )
            with urlrequest.urlopen(kb_req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                kb_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(kb_data["doc_count"], 2)
                ids = {d["doc_id"] for d in kb_data["documents"]}
                self.assertNotIn("sec-exec-ma-brief", ids)
                self.assertNotIn("hr-comp-bands-2026", ids)

            ov_req = urlrequest.Request(
                f"{base}/internal/overview?tenant_id=acme-corp&is_admin=false&acl_scopes=public,support",
                headers={"X-Internal-Token": secret},
            )
            with urlrequest.urlopen(ov_req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                ov_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(ov_data["corpus"]["documents"], 2)
                node_ids = {n["entity_id"] for n in ov_data["graph"]["nodes"]}
                self.assertNotIn("ProjectHorizon", node_ids)

            # 5. Oversized POST body (> 512 bytes) -> 413 Payload Too Large
            big_payload = json.dumps({"query": "x" * 1024, "tenant_id": "acme-corp", "acl_scopes": ["public"]}).encode("utf-8")
            big_req = urlrequest.Request(
                f"{base}/internal/query",
                data=big_payload,
                method="POST",
                headers={"Content-Type": "application/json", "X-Internal-Token": secret},
            )
            with self.assertRaises(urlerror.HTTPError) as ctx_413:
                urlrequest.urlopen(big_req, timeout=5)
            self.assertEqual(ctx_413.exception.code, 413)
        finally:
            server.shutdown()
            server.server_close()

    def test_sigterm_graceful_shutdown(self) -> None:
        py_dir = Path(__file__).resolve().parents[1]
        env = dict(os.environ)
        env["PYTHONPATH"] = str(py_dir)
        env["VECTOR_STORE_BACKEND"] = "memory"
        env["GRAPH_STORE_BACKEND"] = "memory"
        env.pop("INTERNAL_AUTH_TOKEN", None)

        proc = subprocess.Popen(
            [sys.executable, "-m", "know_ai.server", "--host", "127.0.0.1", "--port", "0"],
            cwd=py_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            ready_url = ""
            deadline = time.time() + 10.0
            while time.time() < deadline:
                line = proc.stdout.readline() if proc.stdout else ""
                if "KNOW_AI_ENGINE_READY " in line:
                    ready_url = line.strip().split("KNOW_AI_ENGINE_READY ", 1)[1].strip()
                    break
            self.assertTrue(ready_url.startswith("http://127.0.0.1:"), f"Server did not start cleanly: {ready_url}")

            with urlrequest.urlopen(f"{ready_url}/healthz", timeout=5) as resp:
                self.assertEqual(resp.status, 200)

            proc.send_signal(signal.SIGTERM)
            exit_code = proc.wait(timeout=5.0)
            stderr_text = proc.stderr.read() if proc.stderr else ""
            self.assertEqual(exit_code, 0, f"Expected clean SIGTERM exit 0, got {exit_code}: {stderr_text}")
            self.assertIn("SIGTERM", stderr_text)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3.0)


if __name__ == "__main__":
    unittest.main()
