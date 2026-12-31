"""Live Docker Infrastructure E2E test: real Kafka + Milvus Standalone + Neo4j Community."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib import error as urlerror
from urllib import request as urlrequest

from neo4j import GraphDatabase
from pymilvus import MilvusClient


def http_json(
    method: str,
    url: str,
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urlrequest.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urlerror.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {"raw": raw}
        return exc.code, body


def wait_for_ready_line(proc: subprocess.Popen[str], prefix: str, timeout_s: float = 30.0) -> str:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if proc.poll() is not None:
            stderr = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"Process exited early (code={proc.returncode}): {stderr}")
        line = proc.stdout.readline() if proc.stdout else ""
        if line and prefix in line:
            return line.strip().split(prefix, 1)[1].strip()
        time.sleep(0.05)
    raise TimeoutError(f"Timed out waiting for {prefix}")


def wait_for_neo4j_bolt(uri: str, user: str, password: str, timeout_s: float = 45.0) -> None:
    deadline = time.time() + timeout_s
    last_err: Exception | None = None
    while time.time() < deadline:
        try:
            driver = GraphDatabase.driver(uri, auth=(user, password))
            try:
                driver.verify_connectivity()
                return
            finally:
                driver.close()
        except Exception as exc:
            last_err = exc
            time.sleep(1.5)
    raise RuntimeError(f"Neo4j bolt not ready at {uri}: {last_err}")


def wait_for_milvus(uri: str, timeout_s: float = 45.0) -> None:
    deadline = time.time() + timeout_s
    last_err: Exception | None = None
    while time.time() < deadline:
        try:
            client = MilvusClient(uri=uri)
            try:
                client.list_collections()
                return
            finally:
                client.close()
        except Exception as exc:
            last_err = exc
            time.sleep(1.5)
    raise RuntimeError(f"Milvus gRPC not ready at {uri}: {last_err}")


def reset_test_state(milvus_uri: str, collection: str, neo4j_uri: str, neo4j_user: str, neo4j_password: str, tenant_id: str) -> None:
    """Clear previous run artifacts for deterministic verification while leaving clean populated state at the end."""
    mclient = MilvusClient(uri=milvus_uri)
    try:
        if mclient.has_collection(collection):
            mclient.drop_collection(collection)
    finally:
        mclient.close()

    driver = GraphDatabase.driver(neo4j_uri, auth=(neo4j_user, neo4j_password))
    try:
        with driver.session() as session:
            session.run("MATCH (n {tenant_id: $t}) DETACH DELETE n", {"t": tenant_id})
    finally:
        driver.close()


def count_milvus_chunks(milvus_uri: str, collection: str, tenant_id: str, doc_id: str | None = None) -> int:
    mclient = MilvusClient(uri=milvus_uri)
    try:
        expr = f'tenant_id == "{tenant_id}"'
        if doc_id:
            expr += f' and doc_id == "{doc_id}"'
        rows = mclient.query(collection_name=collection, filter=expr, output_fields=["chunk_id"])
        return len(rows)
    finally:
        mclient.close()


def inspect_neo4j_counts(neo4j_uri: str, user: str, password: str, tenant_id: str, doc_id: str | None = None) -> dict[str, int]:
    driver = GraphDatabase.driver(neo4j_uri, auth=(user, password))
    try:
        with driver.session() as session:
            if doc_id:
                chunks = session.run(
                    "MATCH (c:Chunk {tenant_id: $t, doc_id: $d}) RETURN count(c) AS cnt",
                    {"t": tenant_id, "d": doc_id},
                ).single()["cnt"]
                edges = session.run(
                    "MATCH ()-[r {tenant_id: $t, doc_id: $d}]->() RETURN count(r) AS cnt",
                    {"t": tenant_id, "d": doc_id},
                ).single()["cnt"]
                return {"chunks": int(chunks), "edges": int(edges)}
            entities = session.run(
                "MATCH (e:Entity {tenant_id: $t}) RETURN count(e) AS cnt",
                {"t": tenant_id},
            ).single()["cnt"]
            chunks = session.run(
                "MATCH (c:Chunk {tenant_id: $t}) RETURN count(c) AS cnt",
                {"t": tenant_id},
            ).single()["cnt"]
            edges = session.run(
                "MATCH (:Entity {tenant_id: $t})-[r {tenant_id: $t}]->(:Entity {tenant_id: $t}) WHERE type(r) <> 'MENTIONS' RETURN count(r) AS cnt",
                {"t": tenant_id},
            ).single()["cnt"]
            links = session.run(
                "MATCH (c:Chunk {tenant_id: $t})-[r:MENTIONS]->(:Entity {tenant_id: $t}) RETURN count(r) AS cnt",
                {"t": tenant_id},
            ).single()["cnt"]
            return {
                "entities": int(entities),
                "chunks": int(chunks),
                "edges": int(edges),
                "chunk_entity_links": int(links),
            }
    finally:
        driver.close()


def load_corpus_payloads(corpus_dir: Path) -> tuple[str, list[dict]]:
    manifest = json.loads((corpus_dir / "manifest.json").read_text(encoding="utf-8"))
    docs: list[dict] = []
    for entry in manifest["documents"]:
        raw = (corpus_dir / entry["file"]).read_text(encoding="utf-8")
        docs.append(
            {
                "doc_id": entry["doc_id"],
                "doc_family": entry.get("doc_family", entry["doc_id"]),
                "source": entry.get("source", "corpus"),
                "tenant_id": entry["tenant_id"],
                "acl_scopes": entry["acl_scopes"],
                "version": entry["version"],
                "effective_at": entry["effective_at"],
                "expires_at": entry.get("expires_at"),
                "raw_content": raw,
                "metadata": entry.get("metadata", {}),
            }
        )
    return manifest["tenant_id"], docs


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    py_dir = root / "services" / "knowledge-engine"
    go_dir = root / "services" / "gateway-sync"
    corpus_dir = root / "data" / "corpus_v1"

    milvus_uri = os.environ.get("MILVUS_URI", "http://127.0.0.1:19530")
    milvus_collection = os.environ.get("MILVUS_COLLECTION", "knowai_chunks")
    neo4j_uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    neo4j_user = os.environ.get("NEO4J_USER", "neo4j")
    neo4j_password = os.environ.get("NEO4J_PASSWORD", "change_me_local_dev")
    kafka_brokers = os.environ.get("KAFKA_BROKERS", "127.0.0.1:9092")
    kafka_topic_sync = os.environ.get("KAFKA_TOPIC_SYNC", "knowai.docs.sync")
    kafka_topic_dlq = os.environ.get("KAFKA_TOPIC_DLQ", "knowai.docs.dlq")
    kafka_group = os.environ.get("KAFKA_CONSUMER_GROUP", "knowai-gateway-sync")

    tenant_id, all_docs = load_corpus_payloads(corpus_dir)

    print("[LIVE-E2E] Verifying live Milvus gRPC and Neo4j Bolt connectivity...")
    wait_for_milvus(milvus_uri)
    wait_for_neo4j_bolt(neo4j_uri, neo4j_user, neo4j_password)
    reset_test_state(milvus_uri, milvus_collection, neo4j_uri, neo4j_user, neo4j_password, tenant_id)
    print("[LIVE-E2E] Milvus and Neo4j ready (clean state initialized).")

    py_proc: subprocess.Popen[str] | None = None
    go_proc: subprocess.Popen[str] | None = None

    with tempfile.TemporaryDirectory(prefix="know-ai-live-e2e-") as tmpdir:
        go_bin = Path(tmpdir) / "gateway"
        print("[LIVE-E2E] Building Go gateway-sync binary...")
        subprocess.run(["go", "build", "-o", str(go_bin), "./cmd/gateway"], cwd=go_dir, check=True)

        try:
            # 1. Start Python Knowledge Engine wired to live Milvus + Neo4j
            py_env = dict(os.environ)
            py_env["PYTHONPATH"] = str(py_dir)
            py_env["VECTOR_STORE_BACKEND"] = "milvus"
            py_env["GRAPH_STORE_BACKEND"] = "neo4j"
            py_env["MILVUS_URI"] = milvus_uri
            py_env["MILVUS_COLLECTION"] = milvus_collection
            py_env["NEO4J_URI"] = neo4j_uri
            py_env["NEO4J_USER"] = neo4j_user
            py_env["NEO4J_PASSWORD"] = neo4j_password
            py_proc = subprocess.Popen(
                [sys.executable, "-m", "know_ai.server", "--host", "127.0.0.1", "--port", "0", "--reference-time", "2026-06-01T00:00:00Z"],
                cwd=py_dir,
                env=py_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            engine_url = wait_for_ready_line(py_proc, "KNOW_AI_ENGINE_READY ")
            print(f"[LIVE-E2E] Python Knowledge Engine (milvus+neo4j) ready at {engine_url}")

            # 2. Start Go Gateway wired to live Kafka
            go_env = dict(os.environ)
            go_env["GATEWAY_ADDR"] = "127.0.0.1:0"
            go_env["ENGINE_BASE_URL"] = engine_url
            go_env["ENGINE_TIMEOUT_MS"] = "15000"
            go_env["EVENT_BUS_BACKEND"] = "kafka"
            go_env["KAFKA_BROKERS"] = kafka_brokers
            go_env["KAFKA_TOPIC_SYNC"] = kafka_topic_sync
            go_env["KAFKA_TOPIC_DLQ"] = kafka_topic_dlq
            go_env["KAFKA_CONSUMER_GROUP"] = kafka_group
            go_proc = subprocess.Popen(
                [str(go_bin)],
                cwd=go_dir,
                env=go_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            gateway_url = wait_for_ready_line(go_proc, "KNOW_AI_GATEWAY_READY ")
            print(f"[LIVE-E2E] Go Gateway (kafka) ready at {gateway_url}")

            # 3. Verify /healthz reports active kafka + milvus + neo4j backends
            code, health = http_json("GET", f"{gateway_url}/healthz")
            assert code == 200 and health["status"] == "ok" and health["engine_status"] == "ok", f"Unhealthy: {health}"
            assert health["event_bus_backend"] == "kafka", f"Expected kafka backend: {health}"
            assert health["engine_backends"]["vector_store"]["backend"] == "milvus", f"Expected milvus backend: {health}"
            assert health["engine_backends"]["graph_store"]["backend"] == "neo4j", f"Expected neo4j backend: {health}"
            print("[LIVE-E2E] /healthz confirmed active kafka + milvus + neo4j backends.")

            # 4. Incremental ingest of first 10 docs via real Kafka -> Python -> Milvus + Neo4j
            code, ing = http_json("POST", f"{gateway_url}/v1/ingest", {"documents": all_docs[:10]}, timeout=60.0)
            assert code == 200 and ing["published"] == 10 and ing["applied"] == 10, f"Ingest failed: {ing}"
            print(f"[LIVE-E2E] Incremental ingest via Kafka passed: published={ing['published']} applied={ing['applied']}")

            # Repeat same ingest -> 0 duplicate writes
            code, ing_dup = http_json("POST", f"{gateway_url}/v1/ingest", {"documents": all_docs[:10]}, timeout=30.0)
            assert code == 200 and ing_dup["dedup_skipped"] == 10 and ing_dup["applied"] == 0, f"Dedup failed: {ing_dup}"
            print(f"[LIVE-E2E] Repeat ingest dedup verified: dedup_skipped={ing_dup['dedup_skipped']} applied={ing_dup['applied']}")

            # 5. Double reconcile over full 21-doc inventory
            code, rec1 = http_json("POST", f"{gateway_url}/v1/sync/reconcile", {"tenant_id": tenant_id, "documents": all_docs}, timeout=60.0)
            assert code == 200 and rec1["missing_count"] == 11 and rec1["unchanged_count"] == 10 and rec1["writes_applied"] == 11, f"Reconcile 1 failed: {rec1}"
            print(f"[LIVE-E2E] Reconcile pass 1 via Kafka: missing={rec1['missing_count']} writes={rec1['writes_applied']}")

            milvus_count_after_rec1 = count_milvus_chunks(milvus_uri, milvus_collection, tenant_id)
            neo4j_counts_after_rec1 = inspect_neo4j_counts(neo4j_uri, neo4j_user, neo4j_password, tenant_id)

            code, rec2 = http_json("POST", f"{gateway_url}/v1/sync/reconcile", {"tenant_id": tenant_id, "documents": all_docs}, timeout=30.0)
            assert code == 200 and rec2["events_emitted"] == 0 and rec2["writes_applied"] == 0 and rec2["unchanged_count"] == len(all_docs), f"Reconcile 2 not idempotent: {rec2}"

            milvus_count_after_rec2 = count_milvus_chunks(milvus_uri, milvus_collection, tenant_id)
            neo4j_counts_after_rec2 = inspect_neo4j_counts(neo4j_uri, neo4j_user, neo4j_password, tenant_id)

            code, ov = http_json("GET", f"{gateway_url}/v1/admin/overview?tenant_id={tenant_id}")
            assert code == 200 and ov["corpus"]["documents"] == len(all_docs), f"Bad overview: {ov}"
            expected_chunks = ov["corpus"]["chunks"]
            assert milvus_count_after_rec1 == expected_chunks == milvus_count_after_rec2, (
                f"Milvus chunk count mismatch: rec1={milvus_count_after_rec1} rec2={milvus_count_after_rec2} expected={expected_chunks}"
            )
            assert neo4j_counts_after_rec1 == neo4j_counts_after_rec2, (
                f"Neo4j counts drifted on repeat reconcile: {neo4j_counts_after_rec1} vs {neo4j_counts_after_rec2}"
            )
            assert neo4j_counts_after_rec2["chunks"] == expected_chunks and neo4j_counts_after_rec2["entities"] > 0 and neo4j_counts_after_rec2["edges"] > 0, (
                f"Unexpected Neo4j counts: {neo4j_counts_after_rec2}"
            )
            print(
                f"[LIVE-E2E] Double reconcile 0-duplicate verified directly in Milvus (chunks={milvus_count_after_rec2}) "
                f"and Neo4j (entities={neo4j_counts_after_rec2['entities']}, edges={neo4j_counts_after_rec2['edges']}, chunks={neo4j_counts_after_rec2['chunks']})."
            )

            # 6. Authorized hybrid query (versioned policy v2, never v1)
            code, q_pol = http_json(
                "POST",
                f"{gateway_url}/v1/query",
                {
                    "query": "How many days must production audit logs be retained under the current Data Retention Policy?",
                    "tenant_id": tenant_id,
                    "acl_scopes": ["engineering", "support"],
                },
                headers={"X-Tenant-ID": tenant_id},
            )
            assert code == 200 and not q_pol["abstained"], f"Policy query failed: {q_pol}"
            cited_docs = [c["doc_id"] for c in q_pol["citations"]]
            assert "pol-data-retention-v2" in cited_docs and "pol-data-retention-v1" not in cited_docs, f"Version trap failed: {cited_docs}"
            assert "365 days" in q_pol["answer"] and "[pol-data-retention-v2@v2.0" in q_pol["answer"], f"Missing citation/fact: {q_pol['answer']}"
            assert q_pol["latency_ms"]["vector_ms"] > 0 and q_pol["latency_ms"]["graph_ms"] >= 0 and q_pol["latency_ms"]["gateway_ms"] > 0
            print(
                f"[LIVE-E2E] Authorized V2 hybrid query passed (citations={cited_docs}, "
                f"vector_ms={q_pol['latency_ms']['vector_ms']}, graph_ms={q_pol['latency_ms']['graph_ms']}, gateway_ms={q_pol['latency_ms']['gateway_ms']})"
            )

            # Multi-hop Neo4j graph query (OrderGateway -> TokenVault -> HSMCluster)
            code, q_graph = http_json(
                "POST",
                f"{gateway_url}/v1/query",
                {
                    "query": "What HSM quorum requirement does OrderGateway transitively depend on through TokenVault?",
                    "tenant_id": tenant_id,
                    "acl_scopes": ["engineering"],
                },
                headers={"X-Tenant-ID": tenant_id},
            )
            assert code == 200 and not q_graph["abstained"], f"Multi-hop graph query failed: {q_graph}"
            graph_docs = [c["doc_id"] for c in q_graph["citations"]]
            assert any("hsm" in d for d in graph_docs), f"Expected HSM doc in multi-hop citations: {graph_docs}"
            print(f"[LIVE-E2E] Multi-hop Neo4j graph query passed (citations={graph_docs}, graph_ms={q_graph['latency_ms']['graph_ms']})")

            # 7. Conflict warning query
            code, q_conf = http_json(
                "POST",
                f"{gateway_url}/v1/query",
                {
                    "query": "What is the external vendor VPN timeout policy?",
                    "tenant_id": tenant_id,
                    "acl_scopes": ["engineering", "security"],
                },
            )
            assert code == 200 and not q_conf["abstained"] and len(q_conf["conflict_warnings"]) >= 1, f"Conflict warning missing: {q_conf}"
            print(f"[LIVE-E2E] Conflict warning query passed (warnings={len(q_conf['conflict_warnings'])})")

            # 8. Unauthorized ACL query -> 0 leaks & abstains
            code, q_acl = http_json(
                "POST",
                f"{gateway_url}/v1/query",
                {
                    "query": "What is the acquisition price in Project Horizon?",
                    "tenant_id": tenant_id,
                    "acl_scopes": ["engineering", "support"],
                },
            )
            assert code == 200 and q_acl["abstained"] is True, f"Unauthorized ACL query did not abstain: {q_acl}"
            assert "sec-exec-ma-brief" not in [c["doc_id"] for c in q_acl["retrieved_chunks"]], "ACL LEAK DETECTED!"
            print(f"[LIVE-E2E] Unauthorized ACL query blocked cleanly (abstained=True, reason={q_acl['abstention_reason']})")

            # Cross-tenant query -> HTTP 403
            code, _ = http_json(
                "POST",
                f"{gateway_url}/v1/query",
                {"query": "OrderGateway", "tenant_id": tenant_id, "acl_scopes": ["engineering"]},
                headers={"X-Tenant-ID": "other-tenant"},
            )
            assert code == 403, f"Expected 403 for cross-tenant header, got {code}"
            print("[LIVE-E2E] Cross-tenant boundary rejected with HTTP 403")

            # Unanswerable query -> abstains cleanly
            code, q_abs = http_json(
                "POST",
                f"{gateway_url}/v1/query",
                {
                    "query": "How do I fix ERR_QUANTUM_777 in the satellite cafeteria?",
                    "tenant_id": tenant_id,
                    "acl_scopes": ["engineering"],
                },
            )
            assert code == 200 and q_abs["abstained"] is True, f"Unanswerable query did not abstain: {q_abs}"
            print(f"[LIVE-E2E] Unanswerable query abstained cleanly (reason={q_abs['abstention_reason']})")

            # 9. Delete propagation across BOTH Milvus and Neo4j
            temp_doc = {
                "doc_id": "temp-ephemeral-doc",
                "doc_family": "temp-ephemeral-doc",
                "source": "live-e2e",
                "tenant_id": tenant_id,
                "acl_scopes": ["engineering"],
                "version": "v1.0",
                "effective_at": "2026-05-01T00:00:00Z",
                "raw_content": "# EphemeralService\nDepends-On: OrderGateway\nTemporary code `ERR_TEMP_418` means teapot maintenance.",
                "metadata": {"primary_entity": "EphemeralService"},
            }
            code, ing_tmp = http_json("POST", f"{gateway_url}/v1/ingest", temp_doc)
            assert code == 200 and ing_tmp["applied"] == 1, f"Temp ingest failed: {ing_tmp}"
            assert count_milvus_chunks(milvus_uri, milvus_collection, tenant_id, "temp-ephemeral-doc") == 1
            assert inspect_neo4j_counts(neo4j_uri, neo4j_user, neo4j_password, tenant_id, "temp-ephemeral-doc")["chunks"] == 1

            code, q_before = http_json(
                "POST",
                f"{gateway_url}/v1/query",
                {"query": "What does ERR_TEMP_418 mean?", "tenant_id": tenant_id, "acl_scopes": ["engineering"]},
            )
            assert code == 200 and not q_before["abstained"] and "teapot" in q_before["answer"]

            code, del_res = http_json(
                "POST",
                f"{gateway_url}/v1/ingest",
                {"op": "DELETE", "tenant_id": tenant_id, "doc_id": "temp-ephemeral-doc"},
            )
            assert code == 200 and del_res["applied"] == 1, f"Temp delete failed: {del_res}"
            assert count_milvus_chunks(milvus_uri, milvus_collection, tenant_id, "temp-ephemeral-doc") == 0, "Milvus still has deleted doc!"
            neo_after_del = inspect_neo4j_counts(neo4j_uri, neo4j_user, neo4j_password, tenant_id, "temp-ephemeral-doc")
            assert neo_after_del["chunks"] == 0 and neo_after_del["edges"] == 0, f"Neo4j still has deleted doc: {neo_after_del}"

            code, q_after = http_json(
                "POST",
                f"{gateway_url}/v1/query",
                {"query": "What does ERR_TEMP_418 mean?", "tenant_id": tenant_id, "acl_scopes": ["engineering"]},
            )
            assert code == 200 and q_after["abstained"] is True, f"Deleted doc still retrieved: {q_after}"
            print("[LIVE-E2E] Delete propagation verified directly in BOTH Milvus (0 chunks) and Neo4j (0 chunks, 0 edges).")

            # 10. Verify /v1/metrics and /healthz report active kafka/milvus/neo4j and dlq=0
            code, metrics = http_json("GET", f"{gateway_url}/v1/metrics")
            assert code == 200 and metrics["event_bus_backend"] == "kafka" and metrics["dlq_size"] == 0, f"Bad metrics: {metrics}"
            assert metrics["total_queries"] >= 7 and metrics["sync_events_applied"] >= 23, f"Unexpected metrics: {metrics}"
            print(
                f"[LIVE-E2E] /v1/metrics confirmed: backend={metrics['event_bus_backend']} dlq={metrics['dlq_size']} "
                f"queries={metrics['total_queries']} p50={metrics['p50_latency_ms']}ms p95={metrics['p95_latency_ms']}ms "
                f"sync_applied={metrics['sync_events_applied']} dedup_skipped={metrics['sync_dedup_skipped']}"
            )
            print("[LIVE-E2E] ALL LIVE KAFKA + MILVUS + NEO4J E2E CHECKS PASSED!")
            return 0
        finally:
            for proc in (go_proc, py_proc):
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
