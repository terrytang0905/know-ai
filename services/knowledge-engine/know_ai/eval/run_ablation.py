"""Controlled ablation benchmark runner (B0..B3 offline; B0..B4 with neural Cross-Encoder) on Golden Dataset v1."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from know_ai.eval.corpus_loader import default_repo_root, load_corpus_into_engine
from know_ai.eval.metrics import evaluate_split
from know_ai.retrieval.pipeline import PipelineConfig
from know_ai.retrieval.reranker import (
    DEFAULT_CROSS_ENCODER_MODEL,
    DeterministicCrossEncoder,
    SentenceTransformersCrossEncoder,
)

ABLATION_CONFIGS: dict[str, tuple[str, PipelineConfig]] = {
    "B0_vector_only": (
        "Dense Vector Only (no BM25, no Graph, no Version Governance, no Reranker, no Abstention Gate)",
        PipelineConfig(
            enable_bm25=False,
            enable_vector=True,
            enable_graph=False,
            enable_version_governance=False,
            enable_reranker=False,
            enable_abstention_gate=False,
        ),
    ),
    "B1_hybrid_bm25_vector": (
        "Hybrid BM25 + Dense Vector + RRF (no Graph, no Version Governance, no Reranker, no Abstention Gate)",
        PipelineConfig(
            enable_bm25=True,
            enable_vector=True,
            enable_graph=False,
            enable_version_governance=False,
            enable_reranker=False,
            enable_abstention_gate=False,
        ),
    ),
    "B2_hybrid_bm25_vector_graph": (
        "3-Way Hybrid BM25 + Vector + Graph + RRF (no Version Governance, no Reranker, no Abstention Gate)",
        PipelineConfig(
            enable_bm25=True,
            enable_vector=True,
            enable_graph=True,
            enable_version_governance=False,
            enable_reranker=False,
            enable_abstention_gate=False,
        ),
    ),
    "B3_full_veknow_pipeline": (
        "Full veKnow Pipeline (3-Way Hybrid + Version Governance + Cross-Encoder Rerank + Abstention Gate)",
        PipelineConfig(
            enable_bm25=True,
            enable_vector=True,
            enable_graph=True,
            enable_version_governance=True,
            enable_reranker=True,
            enable_abstention_gate=True,
        ),
    ),
}

NEURAL_ABLATION_CONFIGS: dict[str, tuple[str, PipelineConfig, str]] = {
    "B0_vector_only": (
        ABLATION_CONFIGS["B0_vector_only"][0],
        ABLATION_CONFIGS["B0_vector_only"][1],
        "none",
    ),
    "B1_hybrid_bm25_vector": (
        ABLATION_CONFIGS["B1_hybrid_bm25_vector"][0],
        ABLATION_CONFIGS["B1_hybrid_bm25_vector"][1],
        "none",
    ),
    "B2_hybrid_bm25_vector_graph": (
        ABLATION_CONFIGS["B2_hybrid_bm25_vector_graph"][0],
        ABLATION_CONFIGS["B2_hybrid_bm25_vector_graph"][1],
        "none",
    ),
    "B3_full_veknow_deterministic": (
        "Full veKnow Pipeline with Deterministic Offline Cross-Feature Reranker + Abstention Gate",
        ABLATION_CONFIGS["B3_full_veknow_pipeline"][1],
        "deterministic",
    ),
    "B4_full_veknow_neural_cross_encoder": (
        "Full veKnow Pipeline with Neural Cross-Encoder (cross-encoder/ms-marco-MiniLM-L-6-v2) + Abstention Gate",
        ABLATION_CONFIGS["B3_full_veknow_pipeline"][1],
        "cross-encoder",
    ),
}


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _summarize_language_breakdown(
    per_query: list[dict[str, Any]],
    query_text_by_id: dict[str, str],
) -> dict[str, dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in per_query:
        q_text = query_text_by_id.get(str(row.get("id", "")), "")
        lang = "cjk_or_bilingual" if _has_cjk(q_text) else "english"
        buckets[lang].append(row)

    summary: dict[str, dict[str, Any]] = {}
    for lang, rows in sorted(buckets.items()):
        ans = [r for r in rows if not r["expected_abstain"]]
        abstain = [r for r in rows if r["expected_abstain"]]
        summary[lang] = {
            "total": len(rows),
            "answerable": len(ans),
            "abstain": len(abstain),
            "recall_at_3": round(sum(1 for r in ans if r.get("recall_at_3")) / len(ans), 4) if ans else None,
            "mrr_at_5": round(sum(float(r.get("rr_at_5") or 0.0) for r in ans) / len(ans), 4) if ans else None,
            "citation_support_rate": round(sum(1 for r in ans if r.get("citation_supported")) / len(ans), 4) if ans else None,
            "abstention_accuracy": round(sum(1 for r in abstain if r.get("abstention_correct")) / len(abstain), 4) if abstain else None,
            "hallucination_rate": round(sum(1 for r in rows if r.get("hallucinated")) / len(rows), 4) if rows else None,
        }
    return summary


def run_ablation(
    *,
    corpus_dir: Path | None = None,
    dataset_dir: Path | None = None,
    reports_dir: Path | None = None,
    include_neural: bool = False,
    cross_encoder_model: str = DEFAULT_CROSS_ENCODER_MODEL,
) -> dict[str, Any]:
    root = default_repo_root()
    c_dir = corpus_dir or (root / "data" / "corpus_v1")
    d_dir = dataset_dir or (root / "data" / "golden_dataset_v1")
    r_dir = reports_dir or (root / "reports")
    r_dir.mkdir(parents=True, exist_ok=True)

    engine, manifest = load_corpus_into_engine(c_dir)
    splits = {
        "dev_regression": json.loads((d_dir / "dev_regression.json").read_text(encoding="utf-8")),
        "blind_holdout": json.loads((d_dir / "blind_holdout.json").read_text(encoding="utf-8")),
    }

    det_reranker = DeterministicCrossEncoder()
    neural_reranker: SentenceTransformersCrossEncoder | None = None
    if include_neural:
        neural_reranker = SentenceTransformersCrossEncoder(model_name=cross_encoder_model)
        # Warm up model outside timed evaluation loops so P50/P95 measure true inference latency
        neural_reranker.warmup()

    results: dict[str, Any] = {
        "ablation_version": "v2" if include_neural else "v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "corpus_version": manifest.get("corpus_version"),
        "corpus_stats": engine.stats(),
        "dataset_version": splits["dev_regression"].get("dataset_version"),
        "cross_encoder_model": cross_encoder_model if include_neural else None,
        "splits": {},
    }

    for split_name, dataset in splits.items():
        split_out: dict[str, Any] = {}
        query_text_by_id = {str(q["id"]): str(q.get("query", "")) for q in (dataset.get("queries") or [])}
        if include_neural:
            for cfg_name, (desc, cfg, reranker_mode) in NEURAL_ABLATION_CONFIGS.items():
                if reranker_mode == "cross-encoder":
                    assert neural_reranker is not None
                    engine.reranker = neural_reranker
                    engine.pipeline.reranker = neural_reranker
                    desc_actual = desc.replace(DEFAULT_CROSS_ENCODER_MODEL, cross_encoder_model)
                else:
                    engine.reranker = det_reranker
                    engine.pipeline.reranker = det_reranker
                    desc_actual = desc
                eval_res = evaluate_split(engine, dataset, cfg)
                eval_res["description"] = desc_actual
                eval_res["reranker_backend"] = reranker_mode
                eval_res["language_breakdown"] = _summarize_language_breakdown(
                    eval_res["per_query"], query_text_by_id
                )
                split_out[cfg_name] = eval_res
        else:
            engine.reranker = det_reranker
            engine.pipeline.reranker = det_reranker
            for cfg_name, (desc, cfg) in ABLATION_CONFIGS.items():
                eval_res = evaluate_split(engine, dataset, cfg)
                eval_res["description"] = desc
                split_out[cfg_name] = eval_res
        results["splits"][split_name] = split_out

    if include_neural:
        json_path = r_dir / "ablation_v2.json"
        md_path = r_dir / "ablation_v2.md"
    else:
        json_path = r_dir / "ablation_v1.json"
        md_path = r_dir / "ablation_v1.md"

    json_path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown_report(results), encoding="utf-8")
    return results


def render_markdown_report(results: dict[str, Any]) -> str:
    is_v2 = results.get("ablation_version") == "v2"
    title = (
        "# Know AI Phase 2B — Golden Dataset Ablation Report (v2: B0..B4 with Neural Cross-Encoder)"
        if is_v2
        else "# Know AI Phase 1 — Golden Dataset Ablation Report (v1)"
    )
    lines: list[str] = [
        title,
        "",
        f"- **Generated (UTC)**: `{results['generated_at_utc']}`",
        f"- **Corpus Version**: `{results['corpus_version']}` (`{results['corpus_stats']['documents']}` docs, `{results['corpus_stats']['chunks']}` chunks, `{results['corpus_stats']['graph']['entities']}` entities, `{results['corpus_stats']['graph']['edges']}` edges)",
        f"- **Golden Dataset Version**: `{results['dataset_version']}` (strictly separated `dev_regression` and `blind_holdout`)",
        f"- **Lifecycle Governance**: `{results['corpus_stats']['lifecycle_counts']}`",
    ]
    if is_v2:
        lines.append(f"- **Neural Cross-Encoder (`B4`)**: `{results.get('cross_encoder_model')}` (sigmoid-normalized logits, CPU inference, warmed up before timing)")
    lines.append("")

    for split_name in ("dev_regression", "blind_holdout"):
        split_data = results["splits"][split_name]
        first_cfg = next(iter(split_data.values()))
        denoms = first_cfg["denominators"]
        lines.extend(
            [
                f"## Split: `{split_name}` (Total={denoms['total_queries']}, Answerable={denoms['answerable_queries']}, Abstain/ACL={denoms['abstain_queries']})",
                "",
                "| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for cfg_name, cfg_out in split_data.items():
            m = cfg_out["metrics"]
            lines.append(
                f"| `{cfg_name}` | {m['recall_at_3']:.4f} | {m['mrr_at_5']:.4f} | "
                f"{m['abstention_accuracy']:.4f} | {m['hallucination_rate']:.4f} | "
                f"{m['citation_support_rate']:.4f} | {m['acl_leak_count']} | "
                f"{m['p50_latency_ms']:.3f} | {m['p95_latency_ms']:.3f} |"
            )
        lines.append("")

        if is_v2 and "B3_full_veknow_deterministic" in split_data and "B4_full_veknow_neural_cross_encoder" in split_data:
            b3_lang = split_data["B3_full_veknow_deterministic"].get("language_breakdown", {})
            b4_lang = split_data["B4_full_veknow_neural_cross_encoder"].get("language_breakdown", {})
            lines.extend(
                [
                    f"### Language Breakdown (`{split_name}`: B3 Deterministic vs B4 Neural Cross-Encoder)",
                    "",
                    "| Language Slice | Config | Total | Answerable | Recall@3 | MRR@5 | Citation Support | Abstention Acc | Hallucination |",
                    "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for lang in sorted(set(b3_lang) | set(b4_lang)):
                for label, bucket in (("B3_deterministic", b3_lang.get(lang)), ("B4_neural_ce", b4_lang.get(lang))):
                    if not bucket:
                        continue
                    def _fmt(v: float | None) -> str:
                        return "n/a" if v is None else f"{v:.4f}"
                    lines.append(
                        f"| `{lang}` | `{label}` | {bucket['total']} | {bucket['answerable']} | "
                        f"{_fmt(bucket['recall_at_3'])} | {_fmt(bucket['mrr_at_5'])} | "
                        f"{_fmt(bucket['citation_support_rate'])} | {_fmt(bucket['abstention_accuracy'])} | "
                        f"{_fmt(bucket['hallucination_rate'])} |"
                    )
            lines.append("")

    lines.extend(
        [
            "## Metric Definitions & Fixed Denominators",
            "",
            "- **Recall@3**: Fraction of answerable queries with at least one expected document in top-3 retrieved documents (denominator = answerable queries).",
            "- **MRR@5**: Mean Reciprocal Rank of the first expected document in top-5 retrieved documents (denominator = answerable queries).",
            "- **Abstention Accuracy**: Fraction of unanswerable & unauthorized-ACL queries where the engine abstained with zero forbidden document leaks (denominator = abstain/ACL queries).",
            "- **Hallucination Rate**: Fraction of all queries where the engine answered an unanswerable/unauthorized query, cited a deprecated/forbidden document, or answered without citing any expected document (denominator = total queries).",
            "- **Citation Support Rate**: Fraction of answerable queries answered with valid retrieved citations from an expected active document, zero forbidden citations, and grounded answer facts (denominator = answerable queries).",
            "- **P50 / P95 Latency**: Nearest-rank percentiles over end-to-end KnowledgeEngine query latency (`total_ms`).",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Know AI Golden Dataset v1 ablation benchmark")
    parser.add_argument("--corpus-dir", type=Path, default=None)
    parser.add_argument("--dataset-dir", type=Path, default=None)
    parser.add_argument("--reports-dir", type=Path, default=None)
    parser.add_argument("--include-neural", action="store_true", help="Include B4 neural Cross-Encoder and write ablation_v2.{json,md}")
    parser.add_argument("--cross-encoder-model", default=DEFAULT_CROSS_ENCODER_MODEL)
    args = parser.parse_args()

    results = run_ablation(
        corpus_dir=args.corpus_dir,
        dataset_dir=args.dataset_dir,
        reports_dir=args.reports_dir,
        include_neural=args.include_neural,
        cross_encoder_model=args.cross_encoder_model,
    )
    print(render_markdown_report(results))


if __name__ == "__main__":
    main()
