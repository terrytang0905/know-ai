"""Integration tests for Python HTTP server and Golden Dataset evaluation integrity."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import unittest
from urllib import error as urlerror
from urllib import request as urlrequest

from know_ai.engine import KnowledgeEngine
from know_ai.eval.corpus_loader import default_repo_root
from know_ai.eval.metrics import evaluate_split, percentile
from know_ai.models import DocumentEnvelope
from know_ai.retrieval.pipeline import PipelineConfig
from know_ai.server import create_http_server


class ServerAndEvalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = KnowledgeEngine(reference_time="2026-06-01T00:00:00Z")
        self.server = create_http_server(self.engine, host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)

    def _http_json(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urlrequest.Request(
            url,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        try:
            with urlrequest.urlopen(req, timeout=5.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urlerror.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_http_lifecycle_upsert_query_delete_and_errors(self) -> None:
        code, body = self._http_json("GET", "/healthz")
        self.assertEqual(code, 200)
        self.assertEqual(body["status"], "ok")

        doc = {
            "doc_id": "http-doc-1",
            "doc_family": "http-doc-1",
            "source": "sync-test",
            "tenant_id": "t1",
            "acl_scopes": ["eng"],
            "version": "v1.0",
            "effective_at": "2026-01-01T00:00:00Z",
            "raw_content": "# Sync Test\nError code `ERR_HTTP_502` means gateway upstream reset.",
        }
        code, up1 = self._http_json("POST", "/internal/compile_upsert", doc)
        self.assertEqual(code, 200)
        self.assertEqual(up1["status"], "upserted")

        code, up2 = self._http_json("POST", "/internal/compile_upsert", doc)
        self.assertEqual(code, 200)
        self.assertEqual(up2["status"], "unchanged")

        code, qresp = self._http_json(
            "POST",
            "/internal/query",
            {"query": "What does ERR_HTTP_502 mean?", "tenant_id": "t1", "acl_scopes": ["eng"]},
        )
        self.assertEqual(code, 200)
        self.assertFalse(qresp["abstained"])
        self.assertIn("http-doc-1@v1.0", qresp["answer"])

        # Cross-tenant delete is strictly scoped to 'other' namespace and cannot affect 't1'
        code, other_del = self._http_json("POST", "/internal/delete", {"doc_id": "http-doc-1", "tenant_id": "other"})
        self.assertEqual(code, 200)
        self.assertEqual(other_del["status"], "not_found")
        code, still_there = self._http_json(
            "POST",
            "/internal/query",
            {"query": "What does ERR_HTTP_502 mean?", "tenant_id": "t1", "acl_scopes": ["eng"]},
        )
        self.assertEqual(code, 200)
        self.assertFalse(still_there["abstained"])

        # Authorized delete succeeds
        code, del_resp = self._http_json("POST", "/internal/delete", {"doc_id": "http-doc-1", "tenant_id": "t1"})
        self.assertEqual(code, 200)
        self.assertEqual(del_resp["status"], "deleted")

        # Invalid payload -> 400; unknown route -> 404
        code, _ = self._http_json("POST", "/internal/query", {"query": "", "tenant_id": "t1"})
        self.assertEqual(code, 400)
        code, _ = self._http_json("GET", "/unknown")
        self.assertEqual(code, 404)

    def test_golden_dataset_dev_and_holdout_strictly_disjoint(self) -> None:
        root: Path = default_repo_root()
        dev = json.loads((root / "data" / "golden_dataset_v1" / "dev_regression.json").read_text(encoding="utf-8"))
        hold = json.loads((root / "data" / "golden_dataset_v1" / "blind_holdout.json").read_text(encoding="utf-8"))

        dev_ids = {q["id"] for q in dev["queries"]}
        hold_ids = {q["id"] for q in hold["queries"]}
        self.assertEqual(dev_ids & hold_ids, set())

        dev_texts = {q["query"].strip().lower() for q in dev["queries"]}
        hold_texts = {q["query"].strip().lower() for q in hold["queries"]}
        self.assertEqual(dev_texts & hold_texts, set())

        # Both splits cover all 7 required categories
        required_cats = {
            "exact_code_lookup",
            "semantic_query",
            "multi_hop_graph",
            "table_lookup",
            "deprecated_version_trap",
            "acl_restricted",
            "unanswerable_abstention",
        }
        self.assertEqual({q["category"] for q in dev["queries"]}, required_cats)
        self.assertEqual({q["category"] for q in hold["queries"]}, required_cats)

    def test_percentile_and_metrics_math(self) -> None:
        self.assertEqual(percentile([], 95), 0.0)
        self.assertEqual(percentile([1.0, 2.0, 3.0, 4.0, 5.0], 50), 3.0)
        self.assertEqual(percentile([1.0, 2.0, 3.0, 4.0, 5.0], 95), 5.0)

        eng = KnowledgeEngine()
        eng.compile_upsert(
            DocumentEnvelope(
                doc_id="d1",
                doc_family="d1",
                source="test",
                tenant_id="t1",
                acl_scopes=["eng"],
                version="v1.0",
                effective_at="2026-01-01T00:00:00Z",
                raw_content="# Alpha\nError code `ERR_ALPHA_101` means alpha failed.",
            )
        )
        mini_dataset = {
            "split": "unit",
            "dataset_version": "test",
            "queries": [
                {
                    "id": "q1",
                    "category": "exact_code_lookup",
                    "query": "What does ERR_ALPHA_101 mean?",
                    "tenant_id": "t1",
                    "acl_scopes": ["eng"],
                    "expected_abstain": False,
                    "expected_doc_ids": ["d1"],
                    "forbidden_doc_ids": [],
                    "expected_answer_keywords": ["ERR_ALPHA_101"],
                },
                {
                    "id": "q2",
                    "category": "unanswerable_abstention",
                    "query": "What does ERR_MISSING_404 mean?",
                    "tenant_id": "t1",
                    "acl_scopes": ["eng"],
                    "expected_abstain": True,
                    "expected_doc_ids": [],
                    "forbidden_doc_ids": [],
                    "expected_answer_keywords": [],
                },
            ],
        }
        out = evaluate_split(eng, mini_dataset, PipelineConfig())
        self.assertEqual(out["metrics"]["recall_at_3"], 1.0)
        self.assertEqual(out["metrics"]["mrr_at_5"], 1.0)
        self.assertEqual(out["metrics"]["abstention_accuracy"], 1.0)
        self.assertEqual(out["metrics"]["hallucination_rate"], 0.0)
        self.assertEqual(out["metrics"]["citation_support_rate"], 1.0)


if __name__ == "__main__":
    unittest.main()
