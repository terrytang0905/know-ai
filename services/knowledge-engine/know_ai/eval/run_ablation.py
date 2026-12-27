"""Controlled 4-configuration ablation benchmark runner (B0..B3) on Golden Dataset v1."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from know_ai.eval.corpus_loader import default_repo_root, load_corpus_into_engine
from know_ai.eval.metrics import evaluate_split
from know_ai.retrieval.pipeline import PipelineConfig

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


def run_ablation(
    *,
    corpus_dir: Path | None = None,
    dataset_dir: Path | None = None,
    reports_dir: Path | None = None,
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

    results: dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "corpus_version": manifest.get("corpus_version"),
        "corpus_stats": engine.stats(),
        "dataset_version": splits["dev_regression"].get("dataset_version"),
        "splits": {},
    }

    for split_name, dataset in splits.items():
        split_out: dict[str, Any] = {}
        for cfg_name, (desc, cfg) in ABLATION_CONFIGS.items():
            eval_res = evaluate_split(engine, dataset, cfg)
            eval_res["description"] = desc
            split_out[cfg_name] = eval_res
        results["splits"][split_name] = split_out

    json_path = r_dir / "ablation_v1.json"
    md_path = r_dir / "ablation_v1.md"
    json_path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown_report(results), encoding="utf-8")
    return results


def render_markdown_report(results: dict[str, Any]) -> str:
    lines: list[str] = [
        "# Know AI Phase 1 — Golden Dataset Ablation Report (v1)",
        "",
        f"- **Generated (UTC)**: `{results['generated_at_utc']}`",
        f"- **Corpus Version**: `{results['corpus_version']}` (`{results['corpus_stats']['documents']}` docs, `{results['corpus_stats']['chunks']}` chunks, `{results['corpus_stats']['graph']['entities']}` entities, `{results['corpus_stats']['graph']['edges']}` edges)",
        f"- **Golden Dataset Version**: `{results['dataset_version']}` (strictly separated `dev_regression` and `blind_holdout`)",
        f"- **Lifecycle Governance**: `{results['corpus_stats']['lifecycle_counts']}`",
        "",
    ]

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
        for cfg_name in ABLATION_CONFIGS:
            m = split_data[cfg_name]["metrics"]
            lines.append(
                f"| `{cfg_name}` | {m['recall_at_3']:.4f} | {m['mrr_at_5']:.4f} | "
                f"{m['abstention_accuracy']:.4f} | {m['hallucination_rate']:.4f} | "
                f"{m['citation_support_rate']:.4f} | {m['acl_leak_count']} | "
                f"{m['p50_latency_ms']:.3f} | {m['p95_latency_ms']:.3f} |"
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
    args = parser.parse_args()

    results = run_ablation(
        corpus_dir=args.corpus_dir,
        dataset_dir=args.dataset_dir,
        reports_dir=args.reports_dir,
    )
    print(render_markdown_report(results))


if __name__ == "__main__":
    main()
