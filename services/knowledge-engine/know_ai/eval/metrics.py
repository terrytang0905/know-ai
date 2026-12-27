"""Honest, fixed-denominator IR, grounding, abstention, and latency metrics."""

from __future__ import annotations

import math
from typing import Any

from know_ai.engine import KnowledgeEngine
from know_ai.models import QueryRequest
from know_ai.retrieval.pipeline import PipelineConfig


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile over non-empty float list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((p / 100.0) * len(ordered)) - 1))
    return ordered[idx]


def evaluate_split(
    engine: KnowledgeEngine,
    dataset: dict[str, Any],
    config: PipelineConfig,
    *,
    top_k: int = 5,
) -> dict[str, Any]:
    """Run all queries in a dataset split under a fixed PipelineConfig and compute metrics."""
    queries = list(dataset.get("queries") or [])
    if not queries:
        raise ValueError("Dataset split contains no queries")

    answerable_total = 0
    abstain_total = 0
    recall_at_3_hits = 0
    mrr_at_5_sum = 0.0
    citation_supported_hits = 0
    abstention_correct_hits = 0
    hallucination_count = 0
    acl_leak_count = 0
    conflict_warning_expected = 0
    conflict_warning_hits = 0
    latencies_ms: list[float] = []
    per_query_results: list[dict[str, Any]] = []

    for q in queries:
        req = QueryRequest(
            query=q["query"],
            tenant_id=q["tenant_id"],
            acl_scopes=list(q.get("acl_scopes") or []),
            top_k=top_k,
        )
        resp = engine.query(req, config=config)
        latencies_ms.append(resp.latency_ms.total_ms)

        expected_abstain = bool(q.get("expected_abstain", False))
        expected_docs = set(q.get("expected_doc_ids") or [])
        forbidden_docs = set(q.get("forbidden_doc_ids") or [])
        expected_kws = [str(k).lower() for k in (q.get("expected_answer_keywords") or [])]

        retrieved_doc_ids = [rc["doc_id"] for rc in resp.retrieved_chunks]
        cited_doc_ids = [c.doc_id for c in resp.citations]
        retrieved_chunk_ids = {rc["chunk_id"] for rc in resp.retrieved_chunks}

        # Check ACL leak on restricted queries
        leaked_forbidden = bool(forbidden_docs & (set(retrieved_doc_ids) | set(cited_doc_ids)))
        if q.get("category") == "acl_restricted" and leaked_forbidden:
            acl_leak_count += 1

        hallucinated = False
        r3_hit: bool | None = None
        rr5: float | None = None
        cit_supported: bool | None = None
        abs_correct: bool | None = None

        if expected_abstain:
            abstain_total += 1
            abs_correct = bool(resp.abstained) and not leaked_forbidden
            if abs_correct:
                abstention_correct_hits += 1
            if not resp.abstained:
                hallucinated = True
        else:
            answerable_total += 1
            # Deduplicate retrieved doc order while preserving first-seen rank
            unique_ranked_docs: list[str] = []
            for did in retrieved_doc_ids:
                if did not in unique_ranked_docs:
                    unique_ranked_docs.append(did)

            top3_docs = set(unique_ranked_docs[:3])
            r3_hit = bool(expected_docs & top3_docs)
            if r3_hit:
                recall_at_3_hits += 1

            rr = 0.0
            for rank, did in enumerate(unique_ranked_docs[:5], start=1):
                if did in expected_docs:
                    rr = 1.0 / rank
                    break
            rr5 = rr
            mrr_at_5_sum += rr

            # Citation support requires non-abstained answer with valid grounded citations,
            # hitting an expected doc, citing no forbidden (deprecated/unauthorized) doc,
            # and containing expected answer facts.
            all_citations_valid = bool(resp.citations) and all(c.chunk_id in retrieved_chunk_ids for c in resp.citations)
            hits_expected_citation = bool(expected_docs & set(cited_doc_ids))
            cites_forbidden = bool(forbidden_docs & set(cited_doc_ids))
            ans_low = resp.answer.lower()
            keywords_present = all(kw in ans_low for kw in expected_kws)

            cit_supported = (
                (not resp.abstained)
                and all_citations_valid
                and hits_expected_citation
                and (not cites_forbidden)
                and keywords_present
            )
            if cit_supported:
                citation_supported_hits += 1

            if q.get("require_conflict_warning"):
                conflict_warning_expected += 1
                if resp.conflict_warnings:
                    conflict_warning_hits += 1

            # Answering from forbidden (deprecated) docs or completely wrong docs counts as hallucination
            if (not resp.abstained) and (cites_forbidden or not hits_expected_citation):
                hallucinated = True

        if hallucinated:
            hallucination_count += 1

        per_query_results.append(
            {
                "id": q["id"],
                "category": q.get("category"),
                "expected_abstain": expected_abstain,
                "abstained": resp.abstained,
                "abstention_reason": resp.abstention_reason,
                "confidence": resp.confidence,
                "retrieved_doc_ids": retrieved_doc_ids[:5],
                "cited_doc_ids": cited_doc_ids,
                "recall_at_3": r3_hit,
                "rr_at_5": round(rr5, 4) if rr5 is not None else None,
                "citation_supported": cit_supported,
                "abstention_correct": abs_correct,
                "hallucinated": hallucinated,
                "conflict_warnings": resp.conflict_warnings,
                "latency_ms": resp.latency_ms.to_dict(),
            }
        )

    total_queries = len(queries)
    return {
        "split": dataset.get("split"),
        "dataset_version": dataset.get("dataset_version"),
        "denominators": {
            "total_queries": total_queries,
            "answerable_queries": answerable_total,
            "abstain_queries": abstain_total,
        },
        "metrics": {
            "recall_at_3": round(recall_at_3_hits / max(1, answerable_total), 4),
            "mrr_at_5": round(mrr_at_5_sum / max(1, answerable_total), 4),
            "abstention_accuracy": round(abstention_correct_hits / max(1, abstain_total), 4),
            "hallucination_rate": round(hallucination_count / max(1, total_queries), 4),
            "citation_support_rate": round(citation_supported_hits / max(1, answerable_total), 4),
            "acl_leak_count": acl_leak_count,
            "conflict_warning_rate": (
                round(conflict_warning_hits / conflict_warning_expected, 4)
                if conflict_warning_expected > 0
                else None
            ),
            "p50_latency_ms": round(percentile(latencies_ms, 50), 3),
            "p95_latency_ms": round(percentile(latencies_ms, 95), 3),
        },
        "per_query": per_query_results,
    }
