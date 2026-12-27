"""Cross-service Go Gateway <-> Python Knowledge Engine End-to-End integration test."""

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


def http_json(
    method: str,
    url: str,
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urlrequest.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urlrequest.urlopen(req, timeout=10.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urlerror.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def wait_for_ready_line(proc: subprocess.Popen[str], prefix: str, timeout_s: float = 15.0) -> str:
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

    py_proc: subprocess.Popen[str] | None = None
    go_proc: subprocess.Popen[str] | None = None

    with tempfile.TemporaryDirectory(prefix="know-ai-e2e-") as tmpdir:
        go_bin = Path(tmpdir) / "gateway"
        print("[E2E] Building Go gateway-sync binary...")
        subprocess.run(["go", "build", "-o", str(go_bin), "./cmd/gateway"], cwd=go_dir, check=True)

        try:
            # 1. Start Python Knowledge Engine on ephemeral port 0
            py_env = dict(os.environ)
            py_env["PYTHONPATH"] = str(py_dir)
            py_proc = subprocess.Popen(
                [sys.executable, "-m", "know_ai.server", "--host", "127.0.0.1", "--port", "0", "--reference-time", "2026-06-01T00:00:00Z"],
                cwd=py_dir,
                env=py_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            engine_url = wait_for_ready_line(py_proc, "KNOW_AI_ENGINE_READY ")
            print(f"[E2E] Python Knowledge Engine ready at {engine_url}")

            # 2. Start Go Gateway on ephemeral port :0 pointing at Python Knowledge Engine
            go_env = dict(os.environ)
            go_env["GATEWAY_ADDR"] = "127.0.0.1:0"
            go_env["ENGINE_BASE_URL"] = engine_url
            go_env["ENGINE_TIMEOUT_MS"] = "5000"
            go_proc = subprocess.Popen(
                [str(go_bin)],
                cwd=go_dir,
                env=go_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            gateway_url = wait_for_ready_line(go_proc, "KNOW_AI_GATEWAY_READY ")
            print(f"[E2E] Go Gateway ready at {gateway_url}")

            # 3. Verify healthz across both services
            code, health = http_json("GET", f"{gateway_url}/healthz")
            assert code == 200 and health["status"] == "ok" and health["engine_status"] == "ok", f"Unhealthy: {health}"

            # 4. Ingest first 10 docs via Go incremental /v1/ingest, then reconcile full 21-doc inventory
            tenant_id, all_docs = load_corpus_payloads(corpus_dir)
            code, ing = http_json("POST", f"{gateway_url}/v1/ingest", {"documents": all_docs[:10]})
            assert code == 200 and ing["published"] == 10 and ing["applied"] == 10, f"Ingest failed: {ing}"
            print(f"[E2E] Initial incremental ingest: received={ing['received']} applied={ing['applied']}")

            # Repeat same ingest -> must deduplicate all 10 with 0 applied writes
            code, ing_dup = http_json("POST", f"{gateway_url}/v1/ingest", {"documents": all_docs[:10]})
            assert code == 200 and ing_dup["dedup_skipped"] == 10 and ing_dup["applied"] == 0, f"Dedup failed: {ing_dup}"
            print(f"[E2E] Repeat ingest dedup verified: dedup_skipped={ing_dup['dedup_skipped']} applied={ing_dup['applied']}")

            # 5. Reconcile full 21-doc inventory (first run repairs 11 missing docs; second run MUST do 0 writes!)
            code, rec1 = http_json("POST", f"{gateway_url}/v1/sync/reconcile", {"tenant_id": tenant_id, "documents": all_docs})
            assert code == 200 and rec1["missing_count"] == 11 and rec1["unchanged_count"] == 10 and rec1["writes_applied"] == 11, f"Reconcile 1 failed: {rec1}"
            print(f"[E2E] Reconcile pass 1: missing={rec1['missing_count']} unchanged={rec1['unchanged_count']} writes={rec1['writes_applied']}")

            code, rec2 = http_json("POST", f"{gateway_url}/v1/sync/reconcile", {"tenant_id": tenant_id, "documents": all_docs})
            assert code == 200 and rec2["events_emitted"] == 0 and rec2["writes_applied"] == 0 and rec2["unchanged_count"] == len(all_docs), f"Reconcile 2 not idempotent: {rec2}"
            print(f"[E2E] Reconcile pass 2 (idempotency): events={rec2['events_emitted']} writes={rec2['writes_applied']} unchanged={rec2['unchanged_count']}")

            # 6. Authorized query on versioned policy -> must cite v2.0 and never v1.0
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
            print(f"[E2E] Authorized versioned policy query passed (citations={cited_docs}, gateway_ms={q_pol['latency_ms']['gateway_ms']})")

            # 7. Authorized query on conflicting vendor VPN policy -> surfaces conflict warning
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
            print(f"[E2E] Conflict detection query passed (warnings={len(q_conf['conflict_warnings'])})")

            # 8. Unauthorized ACL query -> MUST abstain with zero forbidden doc leaks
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
            print(f"[E2E] Unauthorized ACL query blocked cleanly (abstained=True, reason={q_acl['abstention_reason']})")

            # 9. Cross-tenant header mismatch -> HTTP 403 at Go Gateway boundary
            code, _ = http_json(
                "POST",
                f"{gateway_url}/v1/query",
                {"query": "OrderGateway", "tenant_id": tenant_id, "acl_scopes": ["engineering"]},
                headers={"X-Tenant-ID": "other-tenant"},
            )
            assert code == 403, f"Expected 403 for cross-tenant header, got {code}"
            print("[E2E] Cross-tenant boundary rejected with HTTP 403")

            # 10. Unanswerable out-of-domain query -> MUST abstain
            code, q_abs = http_json(
                "POST",
                f"{gateway_url}/v1/query",
                {
                    "query": "How do I fix ERR_QUANTUM_777 in the satellite cafeteria?",
                    "tenant_id": tenant_id,
                    "acl_scopes": ["engineering"],
                },
            )
            assert code == 200 and q_abs["abstained"] is True, f"Unanswerable query failed to abstain: {q_abs}"
            print(f"[E2E] Unanswerable query abstained cleanly (reason={q_abs['abstention_reason']})")

            # 11. Delete propagation end-to-end
            temp_doc = {
                "doc_id": "temp-ephemeral-doc",
                "doc_family": "temp-ephemeral-doc",
                "source": "e2e",
                "tenant_id": tenant_id,
                "acl_scopes": ["engineering"],
                "version": "v1.0",
                "effective_at": "2026-05-01T00:00:00Z",
                "raw_content": "# Ephemeral\nTemporary code `ERR_TEMP_418` means teapot maintenance.",
            }
            code, _ = http_json("POST", f"{gateway_url}/v1/ingest", temp_doc)
            assert code == 200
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
            assert code == 200 and del_res["applied"] == 1
            code, q_after = http_json(
                "POST",
                f"{gateway_url}/v1/query",
                {"query": "What does ERR_TEMP_418 mean?", "tenant_id": tenant_id, "acl_scopes": ["engineering"]},
            )
            assert code == 200 and q_after["abstained"] is True, f"Deleted doc still retrieved: {q_after}"
            print("[E2E] Delete propagation verified end-to-end")

            # 12. Check Go Gateway /v1/metrics
            code, metrics = http_json("GET", f"{gateway_url}/v1/metrics")
            assert code == 200 and metrics["total_queries"] >= 6 and metrics["dlq_size"] == 0, f"Bad metrics: {metrics}"
            print(
                f"[E2E] Gateway metrics verified: total_queries={metrics['total_queries']} "
                f"abstained={metrics['abstained_queries']} p50={metrics['p50_latency_ms']}ms "
                f"p95={metrics['p95_latency_ms']}ms sync_applied={metrics['sync_events_applied']} "
                f"dedup_skipped={metrics['sync_dedup_skipped']} dlq={metrics['dlq_size']}"
            )
            print("[E2E] ALL CROSS-SERVICE CHECKS PASSED!")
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
