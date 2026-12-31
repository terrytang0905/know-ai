"""Controlled ablation benchmark runner (v1: B0..B3, v2: B0..B4 neural CE, v3: B0..B7 semantic E5 + neural CE)."""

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
from know_ai.retrieval.vector import DEFAULT_EMBEDDING_MODEL, SentenceTransformersEmbedder

ABLATION_CONFIGS: dict[str, tuple[str, PipelineConfig]] = {
    "B0_vector_only": (
        "Dense Vector Only (deterministic 256d, no BM25, no Graph, no Version Governance, no Reranker, no Abstention Gate)",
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

# (description, PipelineConfig, embedder_mode, reranker_mode)
NEURAL_ABLATION_CONFIGS: dict[str, tuple[str, PipelineConfig, str, str]] = {
    "B0_vector_only": (
        ABLATION_CONFIGS["B0_vector_only"][0],
        ABLATION_CONFIGS["B0_vector_only"][1],
        "deterministic",
        "none",
    ),
    "B1_hybrid_bm25_vector": (
        ABLATION_CONFIGS["B1_hybrid_bm25_vector"][0],
        ABLATION_CONFIGS["B1_hybrid_bm25_vector"][1],
        "deterministic",
        "none",
    ),
    "B2_hybrid_bm25_vector_graph": (
        ABLATION_CONFIGS["B2_hybrid_bm25_vector_graph"][0],
        ABLATION_CONFIGS["B2_hybrid_bm25_vector_graph"][1],
        "deterministic",
        "none",
    ),
    "B3_full_veknow_deterministic": (
        "Full veKnow Pipeline with Deterministic 256d Vector + Deterministic Cross-Feature Reranker + Abstention Gate",
        ABLATION_CONFIGS["B3_full_veknow_pipeline"][1],
        "deterministic",
        "deterministic",
    ),
    "B4_full_veknow_neural_cross_encoder": (
        "Full veKnow Pipeline with Deterministic 256d Vector + Neural Cross-Encoder (cross-encoder/ms-marco-MiniLM-L-6-v2) + Abstention Gate",
        ABLATION_CONFIGS["B3_full_veknow_pipeline"][1],
        "deterministic",
        "cross-encoder",
    ),
}

SEMANTIC_ABLATION_CONFIGS: dict[str, tuple[str, PipelineConfig, str, str]] = {
    "B5_semantic_e5_vector_only": (
        "Pure Semantic Vector Only (intfloat/multilingual-e5-small 384d, no BM25, no Graph, no Governance, no Reranker, no Abstention Gate)",
        ABLATION_CONFIGS["B0_vector_only"][1],
        "semantic",
        "none",
    ),
    "B6_full_veknow_semantic_e5_hybrid": (
        "Full veKnow Pipeline with Semantic E5 384d + BM25 + Graph + Governance + Deterministic Cross-Feature Reranker + Abstention Gate",
        ABLATION_CONFIGS["B3_full_veknow_pipeline"][1],
        "semantic",
        "deterministic",
    ),
    "B7_full_veknow_semantic_e5_neural_ce": (
        "Full veKnow Pipeline with Semantic E5 384d + BM25 + Graph + Governance + Neural Cross-Encoder (cross-encoder/ms-marco-MiniLM-L-6-v2) + Abstention Gate",
        ABLATION_CONFIGS["B3_full_veknow_pipeline"][1],
        "semantic",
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
    include_semantic: bool = False,
    cross_encoder_model: str = DEFAULT_CROSS_ENCODER_MODEL,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
) -> dict[str, Any]:
    root = default_repo_root()
    c_dir = corpus_dir or (root / "data" / "corpus_v1")
    d_dir = dataset_dir or (root / "data" / "golden_dataset_v1")
    r_dir = reports_dir or (root / "reports")
    r_dir.mkdir(parents=True, exist_ok=True)

    # Enabling --include-semantic runs full v3 (B0..B7, including neural CE unless explicitly disabled)
    use_neural = include_neural or include_semantic

    det_engine, manifest = load_corpus_into_engine(c_dir)
    splits = {
        "dev_regression": json.loads((d_dir / "dev_regression.json").read_text(encoding="utf-8")),
        "blind_holdout": json.loads((d_dir / "blind_holdout.json").read_text(encoding="utf-8")),
    }

    det_reranker = DeterministicCrossEncoder()
    neural_reranker: SentenceTransformersCrossEncoder | None = None
    if use_neural:
        neural_reranker = SentenceTransformersCrossEncoder(model_name=cross_encoder_model)
        # Warm up model outside timed evaluation loops so P50/P95 measure true inference latency
        neural_reranker.warmup()

    sem_engine = None
    sem_embedder: SentenceTransformersEmbedder | None = None
    if include_semantic:
        sem_embedder = SentenceTransformersEmbedder(model_name=embedding_model)
        sem_embedder.warmup()
        sem_engine, _ = load_corpus_into_engine(c_dir, embedder=sem_embedder)
        # Warm up query path once outside timed evaluation loops
        sem_embedder.embed_query("warmup query")

    version = "v3" if include_semantic else ("v2" if use_neural else "v1")

    results: dict[str, Any] = {
        "ablation_version": version,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "corpus_version": manifest.get("corpus_version"),
        "corpus_stats": det_engine.stats(),
        "dataset_version": splits["dev_regression"].get("dataset_version"),
        "cross_encoder_model": cross_encoder_model if use_neural else None,
        "embedding_model": embedding_model if include_semantic else None,
        "embedding_dimension": sem_embedder.dimension if sem_embedder is not None else 256,
        "splits": {},
    }

    if include_semantic:
        config_plan = {**NEURAL_ABLATION_CONFIGS, **SEMANTIC_ABLATION_CONFIGS}
    elif use_neural:
        config_plan = dict(NEURAL_ABLATION_CONFIGS)
    else:
        config_plan = {}

    for split_name, dataset in splits.items():
        split_out: dict[str, Any] = {}
        query_text_by_id = {str(q["id"]): str(q.get("query", "")) for q in (dataset.get("queries") or [])}
        if config_plan:
            for cfg_name, (desc, cfg, emb_mode, reranker_mode) in config_plan.items():
                target_engine = sem_engine if emb_mode == "semantic" else det_engine
                assert target_engine is not None
                if reranker_mode == "cross-encoder":
                    assert neural_reranker is not None
                    target_engine.reranker = neural_reranker
                    target_engine.pipeline.reranker = neural_reranker
                else:
                    target_engine.reranker = det_reranker
                    target_engine.pipeline.reranker = det_reranker

                desc_actual = (
                    desc.replace(DEFAULT_CROSS_ENCODER_MODEL, cross_encoder_model)
                    .replace(DEFAULT_EMBEDDING_MODEL, embedding_model)
                )
                eval_res = evaluate_split(target_engine, dataset, cfg)
                eval_res["description"] = desc_actual
                eval_res["embedder_backend"] = "sentence-transformers" if emb_mode == "semantic" else "deterministic"
                eval_res["reranker_backend"] = reranker_mode
                eval_res["language_breakdown"] = _summarize_language_breakdown(
                    eval_res["per_query"], query_text_by_id
                )
                split_out[cfg_name] = eval_res
        else:
            det_engine.reranker = det_reranker
            det_engine.pipeline.reranker = det_reranker
            for cfg_name, (desc, cfg) in ABLATION_CONFIGS.items():
                eval_res = evaluate_split(det_engine, dataset, cfg)
                eval_res["description"] = desc
                split_out[cfg_name] = eval_res
        results["splits"][split_name] = split_out

    if include_semantic:
        json_path = r_dir / "ablation_v3.json"
        md_path = r_dir / "ablation_v3.md"
    elif use_neural:
        json_path = r_dir / "ablation_v2.json"
        md_path = r_dir / "ablation_v2.md"
    else:
        json_path = r_dir / "ablation_v1.json"
        md_path = r_dir / "ablation_v1.md"

    json_path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown_report(results), encoding="utf-8")
    return results


def render_markdown_report(results: dict[str, Any]) -> str:
    ver = results.get("ablation_version", "v1")
    is_v3 = ver == "v3"
    is_v2 = ver == "v2"
    if is_v3:
        title = "# Know AI Wave 2B — Golden Dataset Ablation Report (v3: B0..B7 with Multilingual E5 + Neural Cross-Encoder)"
    elif is_v2:
        title = "# Know AI Phase 2B — Golden Dataset Ablation Report (v2: B0..B4 with Neural Cross-Encoder)"
    else:
        title = "# Know AI Phase 1 — Golden Dataset Ablation Report (v1)"

    lines: list[str] = [
        title,
        "",
        f"- **Generated (UTC)**: `{results['generated_at_utc']}`",
        f"- **Corpus Version**: `{results['corpus_version']}` (`{results['corpus_stats']['documents']}` docs, `{results['corpus_stats']['chunks']}` chunks, `{results['corpus_stats']['graph']['entities']}` entities, `{results['corpus_stats']['graph']['edges']}` edges)",
        f"- **Golden Dataset Version**: `{results['dataset_version']}` (strictly separated `dev_regression` and `blind_holdout`)",
        f"- **Lifecycle Governance**: `{results['corpus_stats']['lifecycle_counts']}`",
    ]
    if is_v2 or is_v3:
        lines.append(
            f"- **Neural Cross-Encoder (`B4`, `B7`)**: `{results.get('cross_encoder_model')}` (sigmoid-normalized logits, CPU inference, warmed up before timing)"
        )
    if is_v3:
        lines.append(
            f"- **Semantic Bilingual Embedder (`B5..B7`)**: `{results.get('embedding_model')}` (`{results.get('embedding_dimension', 384)}`-dim, E5 `query:`/`passage:` prefixes, L2-normalized, CPU inference, warmed up before timing)"
        )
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

        lang_cfgs: list[tuple[str, str]] = []
        if is_v3:
            lang_cfgs = [
                ("B0_vector_only", "B0_det_vec"),
                ("B3_full_veknow_deterministic", "B3_det_full"),
                ("B4_full_veknow_neural_cross_encoder", "B4_det_ce"),
                ("B5_semantic_e5_vector_only", "B5_e5_vec"),
                ("B6_full_veknow_semantic_e5_hybrid", "B6_e5_hybrid"),
                ("B7_full_veknow_semantic_e5_neural_ce", "B7_e5_ce"),
            ]
        elif is_v2:
            lang_cfgs = [
                ("B3_full_veknow_deterministic", "B3_deterministic"),
                ("B4_full_veknow_neural_cross_encoder", "B4_neural_ce"),
            ]

        present_lang_cfgs = [(k, lbl) for k, lbl in lang_cfgs if k in split_data]
        if present_lang_cfgs:
            all_langs: set[str] = set()
            for k, _ in present_lang_cfgs:
                all_langs.update((split_data[k].get("language_breakdown") or {}).keys())
            lines.extend(
                [
                    f"### Language Breakdown (`{split_name}`)",
                    "",
                    "| Language Slice | Config | Total | Answerable | Recall@3 | MRR@5 | Citation Support | Abstention Acc | Hallucination |",
                    "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            def _fmt(v: float | None) -> str:
                return "n/a" if v is None else f"{v:.4f}"
            for lang in sorted(all_langs):
                for cfg_key, label in present_lang_cfgs:
                    bucket = (split_data[cfg_key].get("language_breakdown") or {}).get(lang)
                    if not bucket:
                        continue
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
    parser.add_argument("--include-semantic", action="store_true", help="Include B5..B7 semantic E5 + neural CE and write ablation_v3.{json,md}")
    parser.add_argument("--cross-encoder-model", default=DEFAULT_CROSS_ENCODER_MODEL)
    parser.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    args = parser.parse_args()

    results = run_ablation(
        corpus_dir=args.corpus_dir,
        dataset_dir=args.dataset_dir,
        reports_dir=args.reports_dir,
        include_neural=args.include_neural,
        include_semantic=args.include_semantic,
        cross_encoder_model=args.cross_encoder_model,
        embedding_model=args.embedding_model,
    )
    print(render_markdown_report(results))


if __name__ == "__main__":
    main()
