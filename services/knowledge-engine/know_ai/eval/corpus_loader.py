"""Deterministic corpus loader for data/corpus_v1."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from know_ai.engine import KnowledgeEngine
from know_ai.models import DocumentEnvelope
from know_ai.retrieval.vector import Embedder


def default_repo_root(module_path: Path | None = None) -> Path:
    """Resolve repository root (`know-ai/`) safely, including shallow container paths like /app."""
    resolved = Path(module_path or __file__).resolve()
    parents = resolved.parents
    for parent in parents:
        if (parent / "data").is_dir() or (parent / "reports").is_dir():
            return parent
    if len(parents) > 4:
        return parents[4]
    cwd = Path.cwd()
    if (cwd / "data").is_dir() or (cwd / "reports").is_dir():
        return cwd
    app_dir = Path("/app")
    if app_dir.is_dir():
        return app_dir
    return cwd


def load_corpus_manifest(corpus_dir: Path | None = None) -> tuple[dict[str, Any], list[DocumentEnvelope], list[dict[str, Any]]]:
    if corpus_dir is not None:
        base = corpus_dir
    else:
        env_corpus_dir = os.environ.get("KNOW_AI_CORPUS_DIR", "").strip()
        base = Path(env_corpus_dir) if env_corpus_dir else (default_repo_root() / "data" / "corpus_v1")
    manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    ontology_path = base / "ontology.json"
    ontology_terms: list[dict[str, Any]] = []
    if ontology_path.exists():
        ontology_data = json.loads(ontology_path.read_text(encoding="utf-8"))
        ontology_terms = list(ontology_data.get("terms") or [])

    envelopes: list[DocumentEnvelope] = []
    for entry in manifest.get("documents") or []:
        raw_text = (base / entry["file"]).read_text(encoding="utf-8")
        envelopes.append(
            DocumentEnvelope(
                doc_id=entry["doc_id"],
                doc_family=entry.get("doc_family", entry["doc_id"]),
                source=entry.get("source", "corpus"),
                tenant_id=entry["tenant_id"],
                acl_scopes=list(entry.get("acl_scopes") or []),
                version=entry.get("version", "v1.0"),
                effective_at=entry.get("effective_at", ""),
                expires_at=entry.get("expires_at"),
                raw_content=raw_text,
                metadata=dict(entry.get("metadata") or {}),
            )
        )
    return manifest, envelopes, ontology_terms


def load_corpus_into_engine(
    corpus_dir: Path | None = None,
    *,
    embedder: Embedder | None = None,
) -> tuple[KnowledgeEngine, dict[str, Any]]:
    manifest, envelopes, ontology_terms = load_corpus_manifest(corpus_dir)
    engine = KnowledgeEngine(embedder=embedder, reference_time=manifest.get("reference_time"))
    if ontology_terms:
        engine.register_ontology(manifest["tenant_id"], ontology_terms)
    for env in envelopes:
        engine.compile_upsert(env)
    return engine, manifest
