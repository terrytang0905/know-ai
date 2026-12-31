"""Wave 2B tests: Multilingual E5 semantic embedder, Milvus dim safety, and OpenAI-compatible grounded LLM synthesizer."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
import threading
import time
import unittest
from typing import Any
from urllib import request as urlrequest

from know_ai.engine import (
    KnowledgeEngine,
    create_embedder_from_env,
    create_synthesizer_from_env,
)
from know_ai.generation import (
    OpenAICompatibleSynthesizer,
    sanitize_secret_text,
    verify_grounded_synthesis,
)
from know_ai.models import DocumentEnvelope, QueryRequest
from know_ai.retrieval.milvus_store import MilvusVectorStore
from know_ai.retrieval.vector import (
    DEFAULT_EMBEDDING_MODEL,
    DeterministicDenseEmbedder,
    SentenceTransformersEmbedder,
)
from know_ai.server import create_http_server
from tests.test_production_adapters import FakeMilvusClient


class _FakeSentenceTransformer:
    """Deterministic stub verifying E5 query:/passage: prefixing and L2 normalization."""

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim
        self.recorded_inputs: list[list[str]] = []

    def get_sentence_embedding_dimension(self) -> int:
        return self.dim

    def encode(self, texts: list[str], normalize_embeddings: bool = True) -> list[list[float]]:
        self.recorded_inputs.append(list(texts))
        out: list[list[float]] = []
        for t in texts:
            vec = [0.0] * self.dim
            vec[0] = 3.0
            vec[1] = 4.0
            if normalize_embeddings:
                vec[0] = 0.6
                vec[1] = 0.8
            out.append(vec)
        return out


class _MockLLMServer:
    """Local OpenAI-compatible mock chat completions server for testing citation guardrails."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.auth_headers: list[str] = []
        self.response_content: str = ""
        self.status_code: int = 200
        self.delay_sec: float = 0.0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                outer.requests.append(json.loads(raw.decode("utf-8")))
                outer.auth_headers.append(self.headers.get("Authorization", ""))
                if outer.delay_sec > 0:
                    time.sleep(outer.delay_sec)
                if outer.status_code != 200:
                    body = json.dumps({"error": {"message": "upstream failure"}}).encode("utf-8")
                    self.send_response(outer.status_code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = json.dumps(
                    {
                        "id": "chatcmpl-test",
                        "object": "chat.completion",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": outer.response_content},
                                "finish_reason": "stop",
                            }
                        ],
                    }
                ).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)


class Wave2BSemanticAndLLMTests(unittest.TestCase):
    def test_embedder_factory_e5_prefixes_and_milvus_dim_safety(self) -> None:
        env_keys = ("EMBEDDER_BACKEND", "EMBEDDING_MODEL")
        prev = {k: os.environ.get(k) for k in env_keys}
        try:
            os.environ.pop("EMBEDDER_BACKEND", None)
            os.environ.pop("EMBEDDING_MODEL", None)
            det = create_embedder_from_env()
            self.assertIsInstance(det, DeterministicDenseEmbedder)
            self.assertEqual(det.dimension, 256)
            self.assertEqual(det.backend_info()["backend"], "deterministic")

            os.environ["EMBEDDER_BACKEND"] = "sentence-transformers"
            os.environ["EMBEDDING_MODEL"] = DEFAULT_EMBEDDING_MODEL
            sem = create_embedder_from_env()
            self.assertIsInstance(sem, SentenceTransformersEmbedder)
            self.assertEqual(sem.dimension, 384)
            self.assertEqual(sem.backend_info()["model"], DEFAULT_EMBEDDING_MODEL)

            os.environ["EMBEDDER_BACKEND"] = "unknown_embedder"
            with self.assertRaises(ValueError):
                create_embedder_from_env()
        finally:
            for k, v in prev.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        # Verify E5 asymmetric prefixes ("query: " vs "passage: ") and unit L2 normalization
        stub = _FakeSentenceTransformer(dim=384)
        e5 = SentenceTransformersEmbedder(model_name="intfloat/multilingual-e5-small", model=stub)
        q_vec = e5.embed_query("What is the audit retention window?")
        p_vecs = e5.embed_passages(["Audit logs are retained for 365 days."])
        self.assertEqual(len(q_vec), 384)
        self.assertEqual(len(p_vecs[0]), 384)
        self.assertAlmostEqual(math.sqrt(sum(v * v for v in q_vec)), 1.0, places=5)
        self.assertEqual(stub.recorded_inputs[0], ["query: What is the audit retention window?"])
        self.assertEqual(stub.recorded_inputs[1], ["passage: Audit logs are retained for 365 days."])

        # Verify MilvusVectorStore propagates embedder.dimension and rejects mismatched existing collection
        fake_milvus = FakeMilvusClient()
        # Attach describe_collection onto FakeMilvusClient instance to test dim mismatch check
        def _describe(name: str) -> dict[str, Any]:
            schema = fake_milvus.collections[name]["schema"]
            return {"fields": [{"name": f["field_name"], "params": {"dim": f.get("dim")}} for f in schema.fields]}

        fake_milvus.describe_collection = _describe  # type: ignore[attr-defined]

        store_256 = MilvusVectorStore(
            uri="http://fake:19530",
            collection_name="dim_check_col",
            embedder=DeterministicDenseEmbedder(dim=256),
            client=fake_milvus,
        )
        self.assertEqual(store_256.backend_info()["dimension"], 256)

        with self.assertRaises(ValueError) as ctx:
            MilvusVectorStore(
                uri="http://fake:19530",
                collection_name="dim_check_col",
                embedder=e5,
                client=fake_milvus,
            )
        self.assertIn("dim=256", str(ctx.exception))
        self.assertIn("dim=384", str(ctx.exception))

    def test_real_multilingual_e5_small_inference(self) -> None:
        try:
            import sentence_transformers  # noqa: F401
        except ImportError:
            self.skipTest("sentence-transformers not installed")

        e5 = SentenceTransformersEmbedder(model_name=DEFAULT_EMBEDDING_MODEL, device="cpu")
        q_zh = e5.embed_query("生产审计日志需要保留多少天？")
        p_rel = e5.embed_passage("Production audit logs must be retained for 365 days under KAI-POL-001.")
        p_irrel = e5.embed_passage("Cafeteria menu serves seasonal tomato soup on Fridays.")
        self.assertEqual(len(q_zh), 384)
        self.assertEqual(len(p_rel), 384)
        sim_rel = sum(a * b for a, b in zip(q_zh, p_rel))
        sim_irrel = sum(a * b for a, b in zip(q_zh, p_irrel))
        self.assertGreater(sim_rel, sim_irrel)

    def test_openai_compatible_synthesizer_guardrails_fallback_abstention_and_secret_safety(self) -> None:
        mock_llm = _MockLLMServer()
        secret_key = "sk-unit-test-super-secret-do-not-leak-987654"
        try:
            synth = OpenAICompatibleSynthesizer(
                base_url=mock_llm.base_url,
                api_key=secret_key,
                model="deepseek-flash",
                timeout_sec=1.5,
            )
            eng = KnowledgeEngine(synthesizer=synth, reference_time="2026-06-01T00:00:00Z")
            eng.compile_upsert(
                DocumentEnvelope(
                    doc_id="pol-data-retention-v2",
                    doc_family="policy-data-retention",
                    source="policy-portal",
                    tenant_id="acme-corp",
                    acl_scopes=["engineering", "support"],
                    version="v2.0",
                    effective_at="2026-01-01T00:00:00Z",
                    raw_content="# Audit Logs\nProduction audit logs must be retained for 365 days.",
                )
            )
            eng.compile_upsert(
                DocumentEnvelope(
                    doc_id="sec-exec-ma-brief",
                    doc_family="sec-exec-ma-brief",
                    source="legal-vault",
                    tenant_id="acme-corp",
                    acl_scopes=["exec-confidential"],
                    version="v1.0",
                    effective_at="2026-04-01T00:00:00Z",
                    raw_content="# Project Horizon\nAcquisition price is $145M USD.",
                )
            )

            # 1. Valid LLM response with authorized citation passes citation verifier
            mock_llm.response_content = (
                "Production audit logs must be retained for 365 days [pol-data-retention-v2@v2.0 §Audit Logs]."
            )
            r_ok = eng.query(
                QueryRequest(
                    query="How many days must production audit logs be retained?",
                    tenant_id="acme-corp",
                    acl_scopes=["engineering"],
                )
            )
            self.assertFalse(r_ok.abstained)
            self.assertEqual(r_ok.generation_mode, "llm_grounded")
            self.assertEqual(r_ok.generator_model, "deepseek-flash")
            self.assertIsNone(r_ok.fallback_reason)
            self.assertIn("365 days", r_ok.answer)
            self.assertEqual(len(mock_llm.requests), 1)
            self.assertEqual(mock_llm.auth_headers[-1], f"Bearer {secret_key}")

            # 2. Fabricated / unauthorized citation -> rejected & automatic extractive fallback
            mock_llm.response_content = (
                "Audit logs are kept 365 days [pol-data-retention-v2@v2.0 §Audit Logs] and secret [sec-exec-ma-brief@v1.0 §Project Horizon]."
            )
            r_fab = eng.query(
                QueryRequest(
                    query="How many days must production audit logs be retained?",
                    tenant_id="acme-corp",
                    acl_scopes=["engineering"],
                )
            )
            self.assertFalse(r_fab.abstained)
            self.assertEqual(r_fab.generation_mode, "extractive_fallback")
            self.assertIn("unauthorized_or_fabricated_citation:sec-exec-ma-brief", r_fab.fallback_reason or "")
            self.assertNotIn("sec-exec-ma-brief", r_fab.answer)

            # 3. Missing citations -> rejected & automatic extractive fallback
            mock_llm.response_content = "Audit logs must be retained for 365 days without any bracketed citation."
            r_nocite = eng.query(
                QueryRequest(
                    query="How many days must production audit logs be retained?",
                    tenant_id="acme-corp",
                    acl_scopes=["engineering"],
                )
            )
            self.assertEqual(r_nocite.generation_mode, "extractive_fallback")
            self.assertEqual(r_nocite.fallback_reason, "missing_citations")

            # 4. Upstream HTTP 500 -> automatic extractive fallback (and API key never leaked)
            mock_llm.status_code = 500
            r_500 = eng.query(
                QueryRequest(
                    query="How many days must production audit logs be retained?",
                    tenant_id="acme-corp",
                    acl_scopes=["engineering"],
                )
            )
            self.assertEqual(r_500.generation_mode, "extractive_fallback")
            self.assertEqual(r_500.fallback_reason, "llm_http_500")
            self.assertNotIn(secret_key, json.dumps(r_500.to_dict()))

            # 5. Upstream timeout -> automatic extractive fallback
            mock_llm.status_code = 200
            mock_llm.delay_sec = 2.0
            synth_fast = OpenAICompatibleSynthesizer(
                base_url=mock_llm.base_url,
                api_key=secret_key,
                model="deepseek-flash",
                timeout_sec=1.0,
            )
            eng_timeout = KnowledgeEngine(synthesizer=synth_fast, reference_time="2026-06-01T00:00:00Z")
            eng_timeout.compile_upsert(
                DocumentEnvelope(
                    doc_id="pol-data-retention-v2",
                    doc_family="policy-data-retention",
                    source="policy-portal",
                    tenant_id="acme-corp",
                    acl_scopes=["engineering"],
                    version="v2.0",
                    effective_at="2026-01-01T00:00:00Z",
                    raw_content="# Audit Logs\nProduction audit logs must be retained for 365 days.",
                )
            )
            r_to = eng_timeout.query(
                QueryRequest(
                    query="How many days must production audit logs be retained?",
                    tenant_id="acme-corp",
                    acl_scopes=["engineering"],
                )
            )
            self.assertEqual(r_to.generation_mode, "extractive_fallback")
            self.assertEqual(r_to.fallback_reason, "llm_timeout")
            self.assertNotIn(secret_key, json.dumps(r_to.to_dict()))
            mock_llm.delay_sec = 0.0

            # 6. Abstained query (unanswerable code & unauthorized ACL) -> ZERO LLM calls!
            calls_before = len(mock_llm.requests)
            r_abs = eng.query(
                QueryRequest(
                    query="How do I fix ERR_QUANTUM_777 in the satellite cafeteria?",
                    tenant_id="acme-corp",
                    acl_scopes=["engineering"],
                )
            )
            self.assertTrue(r_abs.abstained)
            r_acl = eng.query(
                QueryRequest(
                    query="What is the acquisition price in Project Horizon?",
                    tenant_id="acme-corp",
                    acl_scopes=["engineering"],
                )
            )
            self.assertTrue(r_acl.abstained)
            self.assertEqual(len(mock_llm.requests), calls_before)

            # 7. Secret safety: /healthz and /internal/overview must NEVER contain the API key
            srv = create_http_server(eng, host="127.0.0.1", port=0)
            port = srv.server_address[1]
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                for ep in ("/healthz", "/internal/overview?tenant_id=acme-corp"):
                    with urlrequest.urlopen(f"http://127.0.0.1:{port}{ep}", timeout=5.0) as resp:
                        raw_body = resp.read().decode("utf-8")
                    self.assertNotIn(secret_key, raw_body)
                    parsed = json.loads(raw_body)
                    self.assertIn("embedder", parsed["backends"])
                    self.assertIn("generator", parsed["backends"])
                    self.assertEqual(parsed["backends"]["generator"]["backend"], "openai-compatible")
                    self.assertEqual(parsed["backends"]["generator"]["model"], "deepseek-flash")
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=2.0)

            # 8. Sanitizer strips secret tokens
            redacted = sanitize_secret_text(f"Authorization: Bearer {secret_key} failed", secret_key)
            self.assertNotIn(secret_key, redacted)
            self.assertIn("[REDACTED]", redacted)

            # Direct citation verifier empty test
            ok, reason, _ = verify_grounded_synthesis("   ", [])
            self.assertFalse(ok)
            self.assertEqual(reason, "empty_llm_output")
        finally:
            mock_llm.close()

    def test_synthesizer_factory_from_env(self) -> None:
        env_keys = ("GENERATOR_BACKEND", "LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "DEEPSEEK_API_KEY")
        prev = {k: os.environ.get(k) for k in env_keys}
        try:
            for k in env_keys:
                os.environ.pop(k, None)
            s_def = create_synthesizer_from_env()
            self.assertFalse(s_def.is_llm)
            self.assertEqual(s_def.backend_info()["backend"], "extractive")

            os.environ["GENERATOR_BACKEND"] = "openai-compatible"
            os.environ["DEEPSEEK_API_KEY"] = "sk-env-fallback-key"
            s_llm = create_synthesizer_from_env()
            self.assertTrue(s_llm.is_llm)
            info = s_llm.backend_info()
            self.assertEqual(info["backend"], "openai-compatible")
            self.assertEqual(info["model"], "deepseek-flash")
            self.assertTrue(info["api_key_configured"])
            self.assertNotIn("sk-env-fallback-key", json.dumps(info))

            os.environ["GENERATOR_BACKEND"] = "invalid_gen"
            with self.assertRaises(ValueError):
                create_synthesizer_from_env()
        finally:
            for k, v in prev.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
