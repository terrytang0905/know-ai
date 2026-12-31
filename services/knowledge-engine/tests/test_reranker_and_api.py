"""Unit & neural inference tests for Phase 2B Cross-Encoder reranker, query toggles, and console APIs."""

from __future__ import annotations

import importlib.util
import json
import os
import threading
import unittest
from urllib import request as urlrequest

from know_ai.engine import KnowledgeEngine, create_reranker_from_env
from know_ai.models import CompiledChunk, DocumentEnvelope, QueryRequest, RetrievedChunk
from know_ai.retrieval.reranker import (
    DEFAULT_CROSS_ENCODER_MODEL,
    DeterministicCrossEncoder,
    SentenceTransformersCrossEncoder,
    sigmoid_logit,
)
from know_ai.server import create_http_server


class _FakeNeuralModel:
    def __init__(self, logits: list[float]) -> None:
        self.logits = logits
        self.seen_pairs: list[tuple[str, str]] = []

    def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        self.seen_pairs = list(pairs)
        return list(self.logits[: len(pairs)])


class RerankerAndPhase2BAPITests(unittest.TestCase):
    def test_sigmoid_logit_normalization_and_bounds(self) -> None:
        self.assertAlmostEqual(sigmoid_logit(0.0), 0.5, places=6)
        self.assertGreater(sigmoid_logit(6.0), 0.99)
        self.assertLess(sigmoid_logit(-6.0), 0.01)
        # Extreme logits must not overflow
        self.assertEqual(sigmoid_logit(1000.0), sigmoid_logit(60.0))
        self.assertEqual(sigmoid_logit(-1000.0), sigmoid_logit(-60.0))

    def test_reranker_backend_factory_from_env(self) -> None:
        prev = {k: os.environ.get(k) for k in ("RERANKER_BACKEND", "CROSS_ENCODER_MODEL")}
        try:
            os.environ.pop("RERANKER_BACKEND", None)
            os.environ.pop("CROSS_ENCODER_MODEL", None)
            det = create_reranker_from_env()
            self.assertIsInstance(det, DeterministicCrossEncoder)
            self.assertEqual(det.backend_info()["backend"], "deterministic")

            os.environ["RERANKER_BACKEND"] = "cross-encoder"
            os.environ["CROSS_ENCODER_MODEL"] = DEFAULT_CROSS_ENCODER_MODEL
            ce = create_reranker_from_env()
            self.assertIsInstance(ce, SentenceTransformersCrossEncoder)
            info = ce.backend_info()
            self.assertEqual(info["backend"], "cross-encoder")
            self.assertEqual(info["model"], DEFAULT_CROSS_ENCODER_MODEL)

            os.environ["RERANKER_BACKEND"] = "unknown-reranker"
            with self.assertRaises(ValueError):
                create_reranker_from_env()
        finally:
            for k, v in prev.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_neural_cross_encoder_sigmoid_and_lifecycle_penalty(self) -> None:
        ch_active = CompiledChunk(
            chunk_id="d1::000",
            doc_id="d1",
            doc_family="d1",
            tenant_id="acme",
            acl_scopes=["eng"],
            version="v2.0",
            effective_at="2026-01-01T00:00:00Z",
            content_hash="h1",
            section_path="Retention",
            chunk_type="text",
            text="Audit logs retained 365 days.",
            lifecycle_status="active",
        )
        ch_dep = CompiledChunk(
            chunk_id="d0::000",
            doc_id="d0",
            doc_family="d1",
            tenant_id="acme",
            acl_scopes=["eng"],
            version="v1.0",
            effective_at="2024-01-01T00:00:00Z",
            content_hash="h0",
            section_path="Retention",
            chunk_type="text",
            text="Audit logs retained 180 days.",
            lifecycle_status="deprecated",
        )
        fake = _FakeNeuralModel(logits=[2.0, 2.0])
        ce = SentenceTransformersCrossEncoder(model_name=DEFAULT_CROSS_ENCODER_MODEL, model=fake)
        ranked = ce.rerank("audit log retention", [RetrievedChunk(chunk=ch_dep), RetrievedChunk(chunk=ch_active)])

        self.assertEqual(ranked[0].chunk.doc_id, "d1")
        self.assertAlmostEqual(ranked[0].rerank_score, sigmoid_logit(2.0), places=5)
        self.assertAlmostEqual(ranked[1].rerank_score, max(0.0, sigmoid_logit(2.0) - 0.18), places=5)
        self.assertEqual(len(fake.seen_pairs), 2)

    def test_per_query_retrieval_toggles_and_console_endpoints(self) -> None:
        req = QueryRequest.from_dict(
            {
                "query": "audit logs",
                "tenant_id": "acme",
                "acl_scopes": ["engineering"],
                "enable_bm25": False,
                "enable_vector": True,
                "enable_graph": False,
                "enable_rerank": False,
                "include_deprecated": True,
            }
        )
        self.assertEqual(req.pipeline_config["enable_bm25"], False)
        self.assertEqual(req.pipeline_config["enable_vector"], True)
        self.assertEqual(req.pipeline_config["enable_graph"], False)
        self.assertEqual(req.pipeline_config["enable_reranker"], False)
        self.assertTrue(req.include_deprecated)

        eng = KnowledgeEngine(reference_time="2026-06-01T00:00:00Z")
        eng.compile_upsert(
            DocumentEnvelope(
                doc_id="doc-toggle",
                doc_family="doc-toggle",
                source="test",
                tenant_id="acme",
                acl_scopes=["engineering"],
                version="v1.0",
                effective_at="2026-01-01T00:00:00Z",
                raw_content="# Retention\nAudit logs are retained for 365 days.",
            )
        )
        server = create_http_server(eng, host="127.0.0.1", port=0)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            # /healthz exposes reranker backend metadata
            with urlrequest.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5.0) as r:
                health = json.loads(r.read().decode("utf-8"))
            self.assertEqual(health["backends"]["reranker"]["backend"], "deterministic")

            # /internal/eval/ablations returns real measured ablation JSON
            with urlrequest.urlopen(f"http://127.0.0.1:{port}/internal/eval/ablations", timeout=5.0) as r:
                abl = json.loads(r.read().decode("utf-8"))
            self.assertIn("splits", abl)
            self.assertIn("dev_regression", abl["splits"])
            self.assertIn("blind_holdout", abl["splits"])

            # /internal/corpus/samples returns real 21-doc corpus_v1 payloads
            with urlrequest.urlopen(f"http://127.0.0.1:{port}/internal/corpus/samples", timeout=5.0) as r:
                samples = json.loads(r.read().decode("utf-8"))
            self.assertEqual(len(samples["documents"]), 21)
            self.assertEqual(samples["tenant_id"], "acme-corp")

            # /internal/query respects top-level retrieval toggles
            q_body = json.dumps(
                {
                    "query": "audit logs retained",
                    "tenant_id": "acme",
                    "acl_scopes": ["engineering"],
                    "enable_bm25": False,
                    "enable_vector": True,
                    "enable_graph": False,
                    "enable_rerank": False,
                }
            ).encode("utf-8")
            q_req = urlrequest.Request(
                f"http://127.0.0.1:{port}/internal/query",
                data=q_body,
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urlrequest.urlopen(q_req, timeout=5.0) as r:
                q_resp = json.loads(r.read().decode("utf-8"))
            self.assertEqual(q_resp["latency_ms"]["bm25_ms"], 0.0)
            self.assertEqual(q_resp["latency_ms"]["graph_ms"], 0.0)
            self.assertEqual(q_resp["latency_ms"]["rerank_ms"], 0.0)
            self.assertGreater(q_resp["latency_ms"]["vector_ms"], 0.0)
        finally:
            server.shutdown()
            server.server_close()
            th.join(timeout=2.0)

    @unittest.skipUnless(
        importlib.util.find_spec("sentence_transformers") is not None
        and os.environ.get("KNOWAI_SKIP_NEURAL_TEST") != "1",
        "sentence-transformers not installed in this Python interpreter",
    )
    def test_real_neural_cross_encoder_inference(self) -> None:
        # Verifies real ms-marco-MiniLM-L-6-v2 inference ranks the relevant passage above an irrelevant one.
        relevant = CompiledChunk(
            chunk_id="rel::000",
            doc_id="rel",
            doc_family="rel",
            tenant_id="acme",
            acl_scopes=["engineering"],
            version="v2.0",
            effective_at="2026-01-01T00:00:00Z",
            content_hash="hrel",
            section_path="Data Retention Policy",
            chunk_type="text",
            text="Production audit logs must be retained for 365 days in immutable object storage.",
            lifecycle_status="active",
        )
        irrelevant = CompiledChunk(
            chunk_id="irr::000",
            doc_id="irr",
            doc_family="irr",
            tenant_id="acme",
            acl_scopes=["engineering"],
            version="v1.0",
            effective_at="2026-01-01T00:00:00Z",
            content_hash="hirr",
            section_path="Office Snacks",
            chunk_type="text",
            text="The third-floor kitchen stocks green tea and oat milk every Tuesday.",
            lifecycle_status="active",
        )
        ce = SentenceTransformersCrossEncoder(model_name=DEFAULT_CROSS_ENCODER_MODEL)
        ranked = ce.rerank(
            "How many days must production audit logs be retained?",
            [RetrievedChunk(chunk=irrelevant), RetrievedChunk(chunk=relevant)],
        )
        self.assertEqual(ranked[0].chunk.doc_id, "rel")
        self.assertGreater(ranked[0].rerank_score, 0.8)
        self.assertLess(ranked[1].rerank_score, 0.2)


if __name__ == "__main__":
    unittest.main()
