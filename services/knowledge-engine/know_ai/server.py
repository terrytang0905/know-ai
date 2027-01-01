"""HTTP server for the Python Knowledge Engine (stdlib ThreadingHTTPServer + optional FastAPI adapter)."""

from __future__ import annotations

import argparse
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import sys
import threading
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from know_ai.compiler.parser import parse_uploaded_document
from know_ai.engine import KnowledgeEngine
from know_ai.eval.corpus_loader import default_repo_root, load_corpus_manifest
from know_ai.models import DocumentEnvelope, KnowledgeBase, QueryRequest

DEFAULT_MAX_REQUEST_BODY_BYTES = 16 * 1024 * 1024  # 16 MiB


class PayloadTooLargeError(Exception):
    """Raised when an incoming HTTP request body exceeds MAX_REQUEST_BODY_BYTES."""


def _parse_max_body_bytes(override: int | None = None) -> int:
    if override is not None:
        if override <= 0:
            raise ValueError("max_request_body_bytes must be > 0")
        return int(override)
    raw = os.environ.get("MAX_REQUEST_BODY_BYTES", "").strip()
    if not raw:
        return DEFAULT_MAX_REQUEST_BODY_BYTES
    val = int(raw)
    if val <= 0:
        raise ValueError("MAX_REQUEST_BODY_BYTES must be > 0")
    return val


def _parse_acl_query(qs: dict[str, list[str]]) -> tuple[list[str] | None, bool]:
    """Parse acl_scopes + is_admin/enforce_acl flags from internal query string."""
    raw_scopes = qs.get("acl_scopes", [])
    acl_scopes: list[str] | None = None
    if raw_scopes:
        acl_scopes = [
            s.strip()
            for item in raw_scopes
            for s in item.split(",")
            if s.strip()
        ]
    enforce_param = (qs.get("enforce_acl", [""])[0] or "").strip().lower()
    is_admin_param = (qs.get("is_admin", [""])[0] or "").strip().lower()
    enforce_acl = (enforce_param in {"1", "true", "yes"}) or (is_admin_param in {"0", "false", "no"})
    return acl_scopes, enforce_acl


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
    *,
    internal_auth_token: str | None = None,
    max_request_body_bytes: int | None = None,
) -> ThreadingHTTPServer:
    """Create a zero-dependency threaded HTTP server serving internal Knowledge Engine APIs."""
    expected_token = (
        internal_auth_token
        if internal_auth_token is not None
        else os.environ.get("INTERNAL_AUTH_TOKEN", "")
    ).strip()
    max_body_bytes = _parse_max_body_bytes(max_request_body_bytes)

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

        def _check_internal_auth(self, path: str) -> bool:
            if path == "/healthz" or not expected_token:
                return True
            provided = (self.headers.get("X-Internal-Token") or "").strip()
            if not provided or not hmac.compare_digest(
                provided.encode("utf-8"),
                expected_token.encode("utf-8"),
            ):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "unauthorized: missing or invalid X-Internal-Token"},
                )
                return False
            return True

        def _read_json(self) -> dict[str, Any]:
            raw_len = (self.headers.get("Content-Length") or "0").strip()
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header") from exc
            if length < 0:
                raise ValueError("Invalid negative Content-Length header")
            if length > max_body_bytes:
                raise PayloadTooLargeError(
                    f"Request body exceeds maximum allowed size of {max_body_bytes} bytes"
                )
            raw = self.rfile.read(length) if length > 0 else b"{}"
            if len(raw) > max_body_bytes:
                raise PayloadTooLargeError(
                    f"Request body exceeds maximum allowed size of {max_body_bytes} bytes"
                )
            if not raw.strip():
                return {}
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object")
            return data

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            if not self._check_internal_auth(path):
                return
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
                            "hydrated_kbs": hyd["hydrated_kbs"],
                            "hydrated_memories": hyd["hydrated_memories"],
                            "hydrated_skills": hyd["hydrated_skills"],
                            "hydration": hyd,
                        },
                    )
                elif path == "/internal/stats":
                    self._send_json(HTTPStatus.OK, engine.stats(tenant_id=tenant_id))
                elif path == "/internal/documents":
                    kb_id = (qs.get("kb_id", [""])[0] or "").strip() or None
                    status = (qs.get("status", [""])[0] or "").strip() or None
                    acl_scopes, enforce_acl = _parse_acl_query(qs)
                    docs = engine.list_documents(
                        tenant_id=tenant_id,
                        kb_id=kb_id,
                        status=status,
                        acl_scopes=acl_scopes,
                        enforce_acl=enforce_acl,
                    )
                    self._send_json(
                        HTTPStatus.OK,
                        {"doc_count": len(docs), "documents": docs},
                    )
                elif path == "/internal/kbs":
                    self._send_json(HTTPStatus.OK, {"knowledge_bases": engine.list_kbs(tenant_id=tenant_id)})
                elif path == "/internal/memories":
                    user_id = (qs.get("user_id", [""])[0] or "").strip()
                    memory_type = (qs.get("memory_type", [""])[0] or "").strip() or None
                    status = (qs.get("status", [""])[0] or "").strip() or None
                    agent_id = (qs.get("agent_id", [""])[0] or "").strip() or None
                    session_id = (qs.get("session_id", [""])[0] or "").strip() or None
                    items = engine.memory_engine.list_memories(
                        tenant_id=tenant_id or "",
                        user_id=user_id,
                        memory_type=memory_type,
                        status=status,
                        agent_id=agent_id,
                        session_id=session_id,
                    )
                    self._send_json(
                        HTTPStatus.OK,
                        {"tenant_id": tenant_id, "user_id": user_id, "memories": items},
                    )
                elif path == "/internal/skills":
                    status = (qs.get("status", [""])[0] or "").strip() or None
                    raw_scopes = qs.get("acl_scopes", [])
                    acl_scopes: list[str] | None = None
                    if raw_scopes:
                        acl_scopes = [
                            s.strip()
                            for item in raw_scopes
                            for s in item.split(",")
                            if s.strip()
                        ]
                    include_all = (qs.get("include_all", [""])[0] or "").strip().lower() in {"1", "true", "yes"}
                    skills = engine.skill_engine.list_skills(
                        tenant_id=tenant_id,
                        acl_scopes=acl_scopes,
                        status=status,
                        include_all_for_admin=include_all,
                    )
                    self._send_json(
                        HTTPStatus.OK,
                        {"tenant_id": tenant_id, "skills": skills},
                    )
                elif path.startswith("/internal/kbs/") and path.endswith("/documents"):
                    raw_kb = path[len("/internal/kbs/") : -len("/documents")].strip("/")
                    kb_id = unquote(raw_kb)
                    if not kb_id or "/" in kb_id:
                        raise ValueError("Invalid kb_id path")
                    status = (qs.get("status", [""])[0] or "").strip() or None
                    acl_scopes, enforce_acl = _parse_acl_query(qs)
                    docs = engine.list_documents(
                        tenant_id=tenant_id,
                        kb_id=kb_id,
                        status=status,
                        acl_scopes=acl_scopes,
                        enforce_acl=enforce_acl,
                    )
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "kb_id": kb_id,
                            "tenant_id": tenant_id,
                            "doc_count": len(docs),
                            "documents": docs,
                        },
                    )
                elif path == "/internal/overview":
                    acl_scopes, enforce_acl = _parse_acl_query(qs)
                    self._send_json(
                        HTTPStatus.OK,
                        engine.overview(
                            tenant_id=tenant_id,
                            acl_scopes=acl_scopes,
                            enforce_acl=enforce_acl,
                        ),
                    )
                elif path == "/internal/eval/ablations":
                    self._send_json(HTTPStatus.OK, _load_ablation_report())
                elif path == "/internal/corpus/samples":
                    self._send_json(HTTPStatus.OK, _load_corpus_samples())
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown path: {path}"})
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            if not self._check_internal_auth(path):
                return
            qs = parse_qs(parsed.query)
            tenant_id = (qs.get("tenant_id", [""])[0] or "").strip()
            try:
                if path.startswith("/internal/kbs/"):
                    raw_kb = path[len("/internal/kbs/") :].strip("/")
                    kb_id = unquote(raw_kb)
                    if not kb_id or "/" in kb_id:
                        raise ValueError("Invalid kb_id path")
                    result = engine.delete_kb(tenant_id=tenant_id, kb_id=kb_id)
                    self._send_json(HTTPStatus.OK, result)
                elif path.startswith("/internal/memories/"):
                    raw_mid = path[len("/internal/memories/") :].strip("/")
                    memory_id = unquote(raw_mid)
                    user_id = (qs.get("user_id", [""])[0] or "").strip()
                    if not memory_id or "/" in memory_id:
                        raise ValueError("Invalid memory_id path")
                    result = engine.memory_engine.forget_memory(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        memory_id=memory_id,
                    )
                    self._send_json(HTTPStatus.OK, result)
                elif path.startswith("/internal/skills/"):
                    raw_sid = path[len("/internal/skills/") :].strip("/")
                    skill_id = unquote(raw_sid)
                    if not skill_id or "/" in skill_id:
                        raise ValueError("Invalid skill_id path")
                    result = engine.skill_engine.delete_skill(
                        tenant_id=tenant_id,
                        skill_id=skill_id,
                    )
                    self._send_json(HTTPStatus.OK, result)
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown path: {path}"})
            except PayloadTooLargeError as exc:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
            except PermissionError as exc:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if not self._check_internal_auth(path):
                return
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
                elif path == "/internal/kbs":
                    kb = KnowledgeBase.from_dict(payload)
                    result = engine.upsert_kb(kb)
                    self._send_json(HTTPStatus.OK, result)
                elif path == "/internal/memories":
                    result = engine.memory_engine.write_memory(payload)
                    self._send_json(HTTPStatus.OK, result)
                elif path == "/internal/memories/search":
                    mtypes = payload.get("memory_types")
                    if isinstance(mtypes, str):
                        mtypes = [mtypes]
                    result = engine.memory_engine.search_memories(
                        query=str(payload.get("query", "")),
                        tenant_id=str(payload.get("tenant_id", "")),
                        user_id=str(payload.get("user_id", "")),
                        top_k=int(payload.get("top_k", 5)),
                        agent_id=(str(payload["agent_id"]).strip() if payload.get("agent_id") else None),
                        session_id=(str(payload["session_id"]).strip() if payload.get("session_id") else None),
                        memory_types=list(mtypes) if isinstance(mtypes, list) else None,
                        include_inactive=bool(payload.get("include_inactive", False)),
                    )
                    self._send_json(HTTPStatus.OK, result)
                elif path == "/internal/memories/consolidate":
                    result = engine.memory_engine.consolidate_memories(
                        tenant_id=str(payload.get("tenant_id", "")),
                        user_id=str(payload.get("user_id", "")),
                        session_id=(str(payload["session_id"]).strip() if payload.get("session_id") else None),
                        max_episodic_before_rollup=int(payload.get("max_episodic_before_rollup", 3)),
                    )
                    self._send_json(HTTPStatus.OK, result)
                elif path == "/internal/skills":
                    result = engine.skill_engine.register_skill(payload)
                    self._send_json(HTTPStatus.OK, result)
                elif path == "/internal/skills/route":
                    raw_scopes = payload.get("acl_scopes") or []
                    if isinstance(raw_scopes, str):
                        raw_scopes = [s.strip() for s in raw_scopes.split(",") if s.strip()]
                    min_score = payload.get("min_score")
                    result = engine.skill_engine.route_skills(
                        query=str(payload.get("query", "")),
                        tenant_id=str(payload.get("tenant_id", "")),
                        acl_scopes=list(raw_scopes),
                        top_k=int(payload.get("top_k", 3)),
                        min_score=(float(min_score) if min_score is not None else None),
                    )
                    self._send_json(HTTPStatus.OK, result)
                elif path == "/internal/context/assemble":
                    raw_scopes = payload.get("acl_scopes") or []
                    if isinstance(raw_scopes, str):
                        raw_scopes = [s.strip() for s in raw_scopes.split(",") if s.strip()]
                    raw_kbs: list[str] = []
                    if isinstance(payload.get("kb_ids"), list):
                        raw_kbs.extend(str(k).strip() for k in payload["kb_ids"] if str(k).strip())
                    if payload.get("kb_id"):
                        raw_kbs.append(str(payload["kb_id"]).strip())
                    result = engine.context_assembler.assemble(
                        query=str(payload.get("query", "")),
                        tenant_id=str(payload.get("tenant_id", "")),
                        user_id=str(payload.get("user_id", "")),
                        acl_scopes=list(raw_scopes),
                        kb_ids=list(dict.fromkeys(raw_kbs)),
                        session_id=(str(payload["session_id"]).strip() if payload.get("session_id") else None),
                        agent_id=(str(payload["agent_id"]).strip() if payload.get("agent_id") else None),
                        token_budget=int(payload.get("token_budget", 2000)),
                        include_knowledge=bool(payload.get("include_knowledge", True)),
                        include_memory=bool(payload.get("include_memory", True)),
                        include_skills=bool(payload.get("include_skills", True)),
                        top_k_knowledge=int(payload.get("top_k_knowledge", 3)),
                        top_k_memory=int(payload.get("top_k_memory", 4)),
                        top_k_skills=int(payload.get("top_k_skills", 2)),
                        include_deprecated=bool(payload.get("include_deprecated", False)),
                    )
                    self._send_json(HTTPStatus.OK, result)
                elif path.startswith("/internal/kbs/") and path.endswith("/documents/parse"):
                    filename = str(payload.get("filename", "")).strip()
                    raw_text = str(payload.get("content") or payload.get("raw_content") or "")
                    fmt_hint = str(payload.get("format") or payload.get("source_format") or "").strip() or None
                    canon_fmt, parsed_md = parse_uploaded_document(filename, raw_text, format_hint=fmt_hint)
                    self._send_json(
                        HTTPStatus.OK,
                        {"format": canon_fmt, "markdown": parsed_md, "chars": len(parsed_md)},
                    )
                elif path == "/internal/ontology":
                    tenant_id = str(payload.get("tenant_id", "")).strip()
                    terms = list(payload.get("terms") or [])
                    if not tenant_id:
                        raise ValueError("tenant_id is required")
                    engine.register_ontology(tenant_id, terms)
                    self._send_json(HTTPStatus.OK, {"status": "registered", "tenant_id": tenant_id, "count": len(terms)})
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown path: {path}"})
            except PayloadTooLargeError as exc:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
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
            "hydrated_kbs": hyd["hydrated_kbs"],
            "hydrated_memories": hyd["hydrated_memories"],
            "hydrated_skills": hyd["hydrated_skills"],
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

    @app.get("/internal/kbs")
    def list_kbs(tenant_id: str | None = None) -> dict[str, Any]:
        return {"knowledge_bases": eng.list_kbs(tenant_id=tenant_id)}

    @app.post("/internal/kbs")
    def upsert_kb(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return eng.upsert_kb(KnowledgeBase.from_dict(payload))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/internal/kbs/{kb_id}")
    def delete_kb(kb_id: str, tenant_id: str = "") -> dict[str, Any]:
        try:
            return eng.delete_kb(tenant_id=tenant_id, kb_id=kb_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/internal/kbs/{kb_id}/documents")
    def list_kb_documents(kb_id: str, tenant_id: str | None = None, status: str | None = None) -> dict[str, Any]:
        try:
            return {
                "kb_id": kb_id,
                "tenant_id": tenant_id,
                "documents": eng.list_documents(tenant_id=tenant_id, kb_id=kb_id, status=status),
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/internal/memories")
    def write_memory(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return eng.memory_engine.write_memory(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/internal/memories")
    def list_memories(
        tenant_id: str = "",
        user_id: str = "",
        memory_type: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        try:
            return {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "memories": eng.memory_engine.list_memories(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    memory_type=memory_type,
                    status=status,
                ),
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/internal/memories/search")
    def search_memories(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return eng.memory_engine.search_memories(
                query=str(payload.get("query", "")),
                tenant_id=str(payload.get("tenant_id", "")),
                user_id=str(payload.get("user_id", "")),
                top_k=int(payload.get("top_k", 5)),
                memory_types=payload.get("memory_types"),
                include_inactive=bool(payload.get("include_inactive", False)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/internal/memories/consolidate")
    def consolidate_memories(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return eng.memory_engine.consolidate_memories(
                tenant_id=str(payload.get("tenant_id", "")),
                user_id=str(payload.get("user_id", "")),
                session_id=payload.get("session_id"),
                max_episodic_before_rollup=int(payload.get("max_episodic_before_rollup", 3)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/internal/memories/{memory_id}")
    def forget_memory(memory_id: str, tenant_id: str = "", user_id: str = "") -> dict[str, Any]:
        try:
            return eng.memory_engine.forget_memory(tenant_id=tenant_id, user_id=user_id, memory_id=memory_id)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/internal/skills")
    def register_skill(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return eng.skill_engine.register_skill(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/internal/skills")
    def list_skills(tenant_id: str | None = None, status: str | None = None) -> dict[str, Any]:
        try:
            return {"tenant_id": tenant_id, "skills": eng.skill_engine.list_skills(tenant_id=tenant_id, status=status)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/internal/skills/{skill_id}")
    def delete_skill(skill_id: str, tenant_id: str = "") -> dict[str, Any]:
        try:
            return eng.skill_engine.delete_skill(tenant_id=tenant_id, skill_id=skill_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/internal/skills/route")
    def route_skills(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return eng.skill_engine.route_skills(
                query=str(payload.get("query", "")),
                tenant_id=str(payload.get("tenant_id", "")),
                acl_scopes=list(payload.get("acl_scopes") or []),
                top_k=int(payload.get("top_k", 3)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/internal/context/assemble")
    def assemble_context(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return eng.context_assembler.assemble(
                query=str(payload.get("query", "")),
                tenant_id=str(payload.get("tenant_id", "")),
                user_id=str(payload.get("user_id", "")),
                acl_scopes=list(payload.get("acl_scopes") or []),
                kb_ids=list(payload.get("kb_ids") or []),
                token_budget=int(payload.get("token_budget", 2000)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/internal/query")
    def query(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return eng.query(QueryRequest.from_dict(payload)).to_dict()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app


def install_signal_handlers(server: ThreadingHTTPServer) -> None:
    """Register SIGTERM/SIGINT handlers that gracefully drain in-flight HTTP requests."""
    shutting_down = threading.Event()

    def _handle_signal(signum: int, _frame: Any) -> None:
        if shutting_down.is_set():
            return
        shutting_down.set()
        sig_name = signal.Signals(signum).name if signum in signal.Signals._value2member_map_ else str(signum)
        print(f"[know_ai] Received {sig_name}, draining in-flight requests...", file=sys.stderr, flush=True)
        # server.shutdown() must run on a separate thread from serve_forever() to avoid deadlock.
        threading.Thread(target=server.shutdown, name="know-ai-shutdown", daemon=True).start()

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, _handle_signal)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Know AI Python Knowledge Engine HTTP server")
    parser.add_argument("--host", default=os.environ.get("KNOW_AI_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("KNOW_AI_PORT", "8001")))
    parser.add_argument("--reference-time", default=os.environ.get("KNOW_AI_REFERENCE_TIME", ""))
    args = parser.parse_args()

    engine = KnowledgeEngine.from_env(reference_time=args.reference_time or None)
    server = create_http_server(engine, host=args.host, port=args.port)
    install_signal_handlers(server)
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
