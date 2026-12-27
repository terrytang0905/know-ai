"""Deterministic corpus loader for data/corpus_v1."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from know_ai.engine import KnowledgeEngine
from know_ai.models import DocumentEnvelope


def default_repo_root() -> Path:
    """Resolve repository root (`know-ai/`) from package path."""
    return Path(__file__).resolve().parents[4]


def load_corpus_manifest(corpus_dir: Path | None = None) -> tuple[dict[str, Any], list[DocumentEnvelope], list[dict[str, Any]]]:
    base = corpus_dir or (default_repo_root() / "data" / "corpus_v1")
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


def load_corpus_into_engine(corpus_dir: Path | None = None) -> tuple[KnowledgeEngine, dict[str, Any]]:
    manifest, envelopes, ontology_terms = load_corpus_manifest(corpus_dir)
    engine = KnowledgeEngine(reference_time=manifest.get("reference_time"))
    if ontology_terms:
        engine.register_ontology(manifest["tenant_id"], ontology_terms)
    for env in envelopes:
        engine.compile_upsert(env)
    return engine, manifest
