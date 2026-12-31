"""HTTP server for the Python Knowledge Engine (stdlib ThreadingHTTPServer + optional FastAPI adapter)."""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from know_ai.engine import KnowledgeEngine
from know_ai.eval.corpus_loader import default_repo_root, load_corpus_manifest
from know_ai.models import DocumentEnvelope, QueryRequest


def _load_ablation_report() -> dict[str, Any]:
    reports_dir_env = os.environ.get("KNOW_AI_REPORTS_DIR", "").strip()
    reports_dir = Path(reports_dir_env) if reports_dir_env else (default_repo_root() / "reports")
    for filename in ("ablation_v3.json", "ablation_v2.json", "ablation_v1.json"):
        candidate = reports_dir / filename
        if candidate.exists():
            data = json.loads(candidate.read_text(encoding="utf-8"))
            data["source_file"] = filename
            return data
    raise FileNotFoundError(f"No ablation report found in {reports_dir}")


def _load_corpus_samples() -> dict[str, Any]:
    corpus_dir_env = os.environ.get("KNOW_AI_CORPUS_DIR", "").strip()
    corpus_dir = Path(corpus_dir_env) if corpus_dir_env else (default_repo_root() / "data" / "corpus_v1")
    manifest, envelopes, ontology_terms = load_corpus_manifest(corpus_dir)
    return {
        "corpus_version": manifest.get("corpus_version", "1.0.0"),
        "tenant_id": manifest.get("tenant_id", "acme-corp"),
        "reference_time": manifest.get("reference_time"),
        "documents": [env.to_dict() for env in envelopes],
        "ontology_terms": ontology_terms,
    }


def create_http_server(
    engine: KnowledgeEngine,
    host: str = "127.0.0.1",
    port: int = 8001,
) -> ThreadingHTTPServer:
    """Create a zero-dependency threaded HTTP server serving internal Knowledge Engine APIs."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep server stdout/stderr clean during tests unless KNOW_AI_DEBUG=1
            if os.environ.get("KNOW_AI_DEBUG") == "1":
                super().log_message(format, *args)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            if not raw.strip():
                return {}
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object")
            return data

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            tenant_id = (qs.get("tenant_id", [""])[0] or "").strip() or None

            try:
                if path == "/healthz":
                    hyd = engine.hydration_status()
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "service": "knowledge-engine",
                            "backends": engine.backend_status(),
                            "hydrated_docs": hyd["hydrated_docs"],
                            "hydrated_chunks": hyd["hydrated_chunks"],
                            "hydrated_ontology_terms": hyd["hydrated_ontology_terms"],
                            "hydration": hyd,
                        },
                    )
                elif path == "/internal/stats":
                    self._send_json(HTTPStatus.OK, engine.stats(tenant_id=tenant_id))
                elif path == "/internal/documents":
                    self._send_json(HTTPStatus.OK, {"documents": engine.list_documents(tenant_id=tenant_id)})
                elif path == "/internal/overview":
                    self._send_json(HTTPStatus.OK, engine.overview(tenant_id=tenant_id))
                elif path == "/internal/eval/ablations":
                    self._send_json(HTTPStatus.OK, _load_ablation_report())
                elif path == "/internal/corpus/samples":
                    self._send_json(HTTPStatus.OK, _load_corpus_samples())
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown path: {path}"})
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            try:
                payload = self._read_json()
                if path == "/internal/compile_upsert":
                    env = DocumentEnvelope.from_dict(payload)
                    result = engine.compile_upsert(env)
                    self._send_json(HTTPStatus.OK, result)
                elif path == "/internal/delete":
                    doc_id = str(payload.get("doc_id", "")).strip()
                    tenant_id = str(payload.get("tenant_id", "")).strip() or None
                    result = engine.delete_document(doc_id, tenant_id=tenant_id)
                    self._send_json(HTTPStatus.OK, result)
                elif path == "/internal/query":
                    req = QueryRequest.from_dict(payload)
                    resp = engine.query(req)
                    self._send_json(HTTPStatus.OK, resp.to_dict())
                elif path == "/internal/ontology":
                    tenant_id = str(payload.get("tenant_id", "")).strip()
                    terms = list(payload.get("terms") or [])
                    if not tenant_id:
                        raise ValueError("tenant_id is required")
                    engine.register_ontology(tenant_id, terms)
                    self._send_json(HTTPStatus.OK, {"status": "registered", "tenant_id": tenant_id, "count": len(terms)})
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown path: {path}"})
            except PermissionError as exc:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    ThreadingHTTPServer.allow_reuse_address = True
    return ThreadingHTTPServer((host, port), Handler)


def create_fastapi_app(engine: KnowledgeEngine | None = None):
    """Optional Phase 2 FastAPI adapter (used when FastAPI/uvicorn is preferred)."""
    from fastapi import FastAPI, HTTPException  # type: ignore

    eng = engine or KnowledgeEngine.from_env()
    app = FastAPI(title="Know AI Knowledge Engine", version="0.2.0")

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        hyd = eng.hydration_status()
        return {
            "status": "ok",
            "service": "knowledge-engine",
            "backends": eng.backend_status(),
            "hydrated_docs": hyd["hydrated_docs"],
            "hydrated_chunks": hyd["hydrated_chunks"],
            "hydrated_ontology_terms": hyd["hydrated_ontology_terms"],
            "hydration": hyd,
        }

    @app.get("/internal/stats")
    def stats(tenant_id: str | None = None) -> dict[str, Any]:
        return eng.stats(tenant_id=tenant_id)

    @app.get("/internal/overview")
    def overview(tenant_id: str | None = None) -> dict[str, Any]:
        return eng.overview(tenant_id=tenant_id)

    @app.get("/internal/eval/ablations")
    def eval_ablations() -> dict[str, Any]:
        try:
            return _load_ablation_report()
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/internal/corpus/samples")
    def corpus_samples() -> dict[str, Any]:
        try:
            return _load_corpus_samples()
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/internal/compile_upsert")
    def compile_upsert(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return eng.compile_upsert(DocumentEnvelope.from_dict(payload))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/internal/delete")
    def delete(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return eng.delete_document(
                str(payload.get("doc_id", "")).strip(),
                tenant_id=str(payload.get("tenant_id", "")).strip() or None,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/internal/query")
    def query(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return eng.query(QueryRequest.from_dict(payload)).to_dict()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Know AI Python Knowledge Engine HTTP server")
    parser.add_argument("--host", default=os.environ.get("KNOW_AI_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("KNOW_AI_PORT", "8001")))
    parser.add_argument("--reference-time", default=os.environ.get("KNOW_AI_REFERENCE_TIME", ""))
    args = parser.parse_args()

    engine = KnowledgeEngine.from_env(reference_time=args.reference_time or None)
    server = create_http_server(engine, host=args.host, port=args.port)
    actual_port = server.server_address[1]
    print(f"KNOW_AI_ENGINE_READY http://{args.host}:{actual_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        engine.close()


if __name__ == "__main__":
    main()
