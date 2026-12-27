# Know AI Phase 1 — Golden Dataset Ablation Report (v1)

- **Generated (UTC)**: `2026-12-27T13:37:39.435599+00:00`
- **Corpus Version**: `1.0.0` (`21` docs, `53` chunks, `52` entities, `26` edges)
- **Golden Dataset Version**: `1.0.0` (strictly separated `dev_regression` and `blind_holdout`)
- **Lifecycle Governance**: `{'active': 17, 'deprecated': 2, 'conflicted': 2}`

## Split: `dev_regression` (Total=21, Answerable=15, Abstain/ACL=6)

| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0_vector_only` | 1.0000 | 0.9333 | 0.0000 | 0.4286 | 0.6667 | 0 | 0.902 | 0.973 |
| `B1_hybrid_bm25_vector` | 1.0000 | 0.9333 | 0.0000 | 0.4286 | 0.7333 | 0 | 1.011 | 1.154 |
| `B2_hybrid_bm25_vector_graph` | 1.0000 | 0.8667 | 0.0000 | 0.4286 | 0.6667 | 0 | 1.318 | 2.648 |
| `B3_full_veknow_pipeline` | 1.0000 | 0.9556 | 1.0000 | 0.0000 | 0.8667 | 0 | 2.369 | 3.847 |

## Split: `blind_holdout` (Total=14, Answerable=10, Abstain/ACL=4)

| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0_vector_only` | 0.9000 | 0.8500 | 0.0000 | 0.4286 | 0.8000 | 0 | 0.903 | 1.010 |
| `B1_hybrid_bm25_vector` | 1.0000 | 1.0000 | 0.0000 | 0.4286 | 0.7000 | 0 | 1.018 | 1.134 |
| `B2_hybrid_bm25_vector_graph` | 1.0000 | 0.9500 | 0.0000 | 0.4286 | 0.6000 | 0 | 1.394 | 2.461 |
| `B3_full_veknow_pipeline` | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.8000 | 0 | 2.531 | 3.729 |

## Metric Definitions & Fixed Denominators

- **Recall@3**: Fraction of answerable queries with at least one expected document in top-3 retrieved documents (denominator = answerable queries).
- **MRR@5**: Mean Reciprocal Rank of the first expected document in top-5 retrieved documents (denominator = answerable queries).
- **Abstention Accuracy**: Fraction of unanswerable & unauthorized-ACL queries where the engine abstained with zero forbidden document leaks (denominator = abstain/ACL queries).
- **Hallucination Rate**: Fraction of all queries where the engine answered an unanswerable/unauthorized query, cited a deprecated/forbidden document, or answered without citing any expected document (denominator = total queries).
- **Citation Support Rate**: Fraction of answerable queries answered with valid retrieved citations from an expected active document, zero forbidden citations, and grounded answer facts (denominator = answerable queries).
- **P50 / P95 Latency**: Nearest-rank percentiles over end-to-end KnowledgeEngine query latency (`total_ms`).
