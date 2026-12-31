"""Wave 1 hardening regression tests: container path resolution, startup retries, and abstention threshold."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from know_ai.compiler.neo4j_store import Neo4jGraphStore
from know_ai.engine import KnowledgeEngine, parse_abstention_threshold_from_env
from know_ai.eval import corpus_loader
from know_ai.models import DocumentEnvelope, QueryRequest
from know_ai.retrieval.milvus_store import MilvusVectorStore
from know_ai.server import _load_ablation_report, _load_corpus_samples


class _FlakyMilvusClient:
    """Fails the first N has_collection calls, then behaves like a healthy client."""

    def __init__(self, fail_times: int) -> None:
        self.fail_times = fail_times
        self.calls = 0
        self.loaded = False

    def has_collection(self, name: str) -> bool:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise ConnectionError(f"Milvus gRPC warming up (attempt {self.calls})")
        return True

    def load_collection(self, name: str) -> None:
        self.loaded = True


class _FlakyNeo4jSession:
    def __init__(self, driver: "_FlakyNeo4jDriver") -> None:
        self.driver = driver

    def __enter__(self) -> "_FlakyNeo4jSession":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def run(self, query: str, params: dict | None = None):
        self.driver.calls += 1
        if self.driver.calls <= self.driver.fail_times:
            raise ConnectionError(f"Neo4j Bolt 7687 warming up (attempt {self.driver.calls})")
        return []


class _FlakyNeo4jDriver:
    """Fails the first N session.run calls during _ensure_schema, then succeeds."""

    def __init__(self, fail_times: int) -> None:
        self.fail_times = fail_times
        self.calls = 0

    def session(self, **kwargs):
        return _FlakyNeo4jSession(self)

    def close(self) -> None:
        pass


class Wave1HardeningTests(unittest.TestCase):
    def test_default_repo_root_safe_on_shallow_container_path(self) -> None:
        # Must never raise IndexError: 4 when running from /app/know_ai/eval/corpus_loader.py
        shallow = Path("/app/know_ai/eval/corpus_loader.py")
        root = corpus_loader.default_repo_root(shallow)
        self.assertIsInstance(root, Path)

        with mock.patch.object(corpus_loader, "__file__", str(shallow)):
            root2 = corpus_loader.default_repo_root()
            self.assertIsInstance(root2, Path)

        # When a shallow container parent actually has /data or /reports, it must resolve that parent.
        with tempfile.TemporaryDirectory() as tmp:
            app_root = Path(tmp) / "app"
            (app_root / "data").mkdir(parents=True)
            fake_mod = app_root / "know_ai" / "eval" / "corpus_loader.py"
            fake_mod.parent.mkdir(parents=True)
            fake_mod.write_text("# stub\n", encoding="utf-8")
            self.assertEqual(corpus_loader.default_repo_root(fake_mod), app_root.resolve())

    def test_corpus_and_reports_env_overrides(self) -> None:
        prev_corpus = os.environ.get("KNOW_AI_CORPUS_DIR")
        prev_reports = os.environ.get("KNOW_AI_REPORTS_DIR")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                corpus_dir = tmp_path / "custom_corpus"
                corpus_dir.mkdir()
                (corpus_dir / "doc1.md").write_text("# Custom\nHello custom corpus.\n", encoding="utf-8")
                (corpus_dir / "manifest.json").write_text(
                    json.dumps(
                        {
                            "corpus_version": "9.9.9",
                            "tenant_id": "tenant-custom",
                            "reference_time": "2026-06-01T00:00:00Z",
                            "documents": [
                                {
                                    "doc_id": "custom-1",
                                    "doc_family": "custom-1",
                                    "tenant_id": "tenant-custom",
                                    "acl_scopes": ["engineering"],
                                    "version": "v1.0",
                                    "effective_at": "2026-01-01T00:00:00Z",
                                    "file": "doc1.md",
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                (corpus_dir / "ontology.json").write_text(
                    json.dumps({"terms": [{"entity_id": "CustomSvc", "name": "CustomSvc", "aliases": ["自定义服务"]}]}),
                    encoding="utf-8",
                )

                reports_dir = tmp_path / "custom_reports"
                reports_dir.mkdir()
                (reports_dir / "ablation_v2.json").write_text(
                    json.dumps({"ablation_version": "v2-custom", "splits": {"dev_regression": {}}}),
                    encoding="utf-8",
                )

                os.environ["KNOW_AI_CORPUS_DIR"] = str(corpus_dir)
                os.environ["KNOW_AI_REPORTS_DIR"] = str(reports_dir)

                manifest, docs, terms = corpus_loader.load_corpus_manifest()
                self.assertEqual(manifest["corpus_version"], "9.9.9")
                self.assertEqual(len(docs), 1)
                self.assertEqual(len(terms), 1)

                samples = _load_corpus_samples()
                self.assertEqual(samples["tenant_id"], "tenant-custom")
                self.assertEqual(len(samples["documents"]), 1)
                self.assertEqual(len(samples["ontology_terms"]), 1)

                ablation = _load_ablation_report()
                self.assertEqual(ablation["ablation_version"], "v2-custom")
                self.assertEqual(ablation["source_file"], "ablation_v2.json")
        finally:
            if prev_corpus is None:
                os.environ.pop("KNOW_AI_CORPUS_DIR", None)
            else:
                os.environ["KNOW_AI_CORPUS_DIR"] = prev_corpus
            if prev_reports is None:
                os.environ.pop("KNOW_AI_REPORTS_DIR", None)
            else:
                os.environ["KNOW_AI_REPORTS_DIR"] = prev_reports

    def test_milvus_and_neo4j_startup_retries_recover_from_transient_errors(self) -> None:
        flaky_milvus = _FlakyMilvusClient(fail_times=2)
        vstore = MilvusVectorStore(
            uri="http://fake-milvus:19530",
            collection_name="retry_test",
            client=flaky_milvus,
            connect_retries=4,
            connect_backoff_sec=0.0,
        )
        self.assertEqual(flaky_milvus.calls, 3)
        self.assertTrue(flaky_milvus.loaded)
        vstore.close()

        # Exhausted retries must propagate the underlying error
        always_failing_milvus = _FlakyMilvusClient(fail_times=5)
        with self.assertRaises(ConnectionError):
            MilvusVectorStore(
                uri="http://fake-milvus:19530",
                collection_name="retry_fail",
                client=always_failing_milvus,
                connect_retries=3,
                connect_backoff_sec=0.0,
            )
        self.assertEqual(always_failing_milvus.calls, 3)

        flaky_neo4j = _FlakyNeo4jDriver(fail_times=2)
        gstore = Neo4jGraphStore(
            uri="bolt://fake-neo4j:7687",
            driver=flaky_neo4j,
            connect_retries=4,
            connect_backoff_sec=0.0,
        )
        # 2 failed attempts + 12 schema statements on attempt 3
        self.assertEqual(flaky_neo4j.calls, 14)
        gstore.close()

        always_failing_neo4j = _FlakyNeo4jDriver(fail_times=5)
        with self.assertRaises(ConnectionError):
            Neo4jGraphStore(
                uri="bolt://fake-neo4j:7687",
                driver=always_failing_neo4j,
                connect_retries=3,
                connect_backoff_sec=0.0,
            )
        self.assertEqual(always_failing_neo4j.calls, 3)

    def test_abstention_threshold_env_wiring_and_validation(self) -> None:
        env_keys = (
            "VECTOR_STORE_BACKEND",
            "GRAPH_STORE_BACKEND",
            "RERANKER_BACKEND",
            "KNOW_AI_ABSTENTION_THRESHOLD",
        )
        prev = {k: os.environ.get(k) for k in env_keys}
        try:
            os.environ["VECTOR_STORE_BACKEND"] = "memory"
            os.environ["GRAPH_STORE_BACKEND"] = "memory"
            os.environ["RERANKER_BACKEND"] = "deterministic"

            os.environ.pop("KNOW_AI_ABSTENTION_THRESHOLD", None)
            eng_default = KnowledgeEngine.from_env()
            self.assertAlmostEqual(eng_default.pipeline.config.abstention_threshold, 0.36, places=6)
            self.assertAlmostEqual(eng_default.default_config.abstention_threshold, 0.36, places=6)

            os.environ["KNOW_AI_ABSTENTION_THRESHOLD"] = "0.99"
            eng_strict = KnowledgeEngine.from_env()
            self.assertAlmostEqual(eng_strict.pipeline.config.abstention_threshold, 0.99, places=6)
            self.assertAlmostEqual(eng_strict.default_config.abstention_threshold, 0.99, places=6)

            # High threshold (0.99) causes a normal query with moderate confidence to abstain
            eng_strict.compile_upsert(
                DocumentEnvelope(
                    doc_id="d-thresh",
                    doc_family="d-thresh",
                    source="unit",
                    tenant_id="acme",
                    acl_scopes=["engineering"],
                    version="v1.0",
                    effective_at="2026-01-01T00:00:00Z",
                    raw_content="# Policy\nStandard log retention is 365 days.",
                )
            )
            resp = eng_strict.query(
                QueryRequest.from_dict(
                    {
                        "query": "log retention policy",
                        "tenant_id": "acme",
                        "acl_scopes": ["engineering"],
                        "enable_bm25": True,
                    }
                )
            )
            self.assertTrue(resp.abstained)

            # Invalid threshold values must raise clear ValueError
            for bad in ("-0.1", "1.01", "not-a-float", "nan", "inf"):
                os.environ["KNOW_AI_ABSTENTION_THRESHOLD"] = bad
                with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad!r}"):
                    parse_abstention_threshold_from_env()
                with self.assertRaises(ValueError, msg=f"Expected ValueError from from_env for {bad!r}"):
                    KnowledgeEngine.from_env()
        finally:
            for k, v in prev.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
