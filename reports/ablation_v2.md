# Know AI Phase 2B — Golden Dataset Ablation Report (v2: B0..B4 with Neural Cross-Encoder)

- **Generated (UTC)**: `2026-12-28T06:53:41.700905+00:00`
- **Corpus Version**: `1.0.0` (`21` docs, `53` chunks, `52` entities, `26` edges)
- **Golden Dataset Version**: `1.0.0` (strictly separated `dev_regression` and `blind_holdout`)
- **Lifecycle Governance**: `{'active': 17, 'deprecated': 2, 'conflicted': 2}`
- **Neural Cross-Encoder (`B4`)**: `cross-encoder/ms-marco-MiniLM-L-6-v2` (sigmoid-normalized logits, CPU inference, warmed up before timing)

## Split: `dev_regression` (Total=21, Answerable=15, Abstain/ACL=6)

| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0_vector_only` | 1.0000 | 0.9333 | 0.0000 | 0.4286 | 0.6667 | 0 | 1.413 | 1.782 |
| `B1_hybrid_bm25_vector` | 1.0000 | 0.9333 | 0.0000 | 0.4286 | 0.7333 | 0 | 1.126 | 1.371 |
| `B2_hybrid_bm25_vector_graph` | 1.0000 | 0.8667 | 0.0000 | 0.4286 | 0.6667 | 0 | 1.237 | 2.550 |
| `B3_full_veknow_deterministic` | 1.0000 | 0.9556 | 1.0000 | 0.0000 | 0.8667 | 0 | 2.296 | 3.764 |
| `B4_full_veknow_neural_cross_encoder` | 1.0000 | 0.9333 | 1.0000 | 0.0000 | 0.8000 | 0 | 109.469 | 152.087 |

### Language Breakdown (`dev_regression`: B3 Deterministic vs B4 Neural Cross-Encoder)

| Language Slice | Config | Total | Answerable | Recall@3 | MRR@5 | Citation Support | Abstention Acc | Hallucination |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `cjk_or_bilingual` | `B3_deterministic` | 2 | 2 | 1.0000 | 0.6666 | 0.5000 | n/a | 0.0000 |
| `cjk_or_bilingual` | `B4_neural_ce` | 2 | 2 | 1.0000 | 0.5000 | 0.0000 | n/a | 0.0000 |
| `english` | `B3_deterministic` | 19 | 13 | 1.0000 | 1.0000 | 0.9231 | 1.0000 | 0.0000 |
| `english` | `B4_neural_ce` | 19 | 13 | 1.0000 | 1.0000 | 0.9231 | 1.0000 | 0.0000 |

## Split: `blind_holdout` (Total=14, Answerable=10, Abstain/ACL=4)

| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0_vector_only` | 0.9000 | 0.8500 | 0.0000 | 0.4286 | 0.8000 | 0 | 0.914 | 1.024 |
| `B1_hybrid_bm25_vector` | 1.0000 | 1.0000 | 0.0000 | 0.4286 | 0.7000 | 0 | 1.033 | 1.152 |
| `B2_hybrid_bm25_vector_graph` | 1.0000 | 0.9500 | 0.0000 | 0.4286 | 0.6000 | 0 | 1.409 | 2.599 |
| `B3_full_veknow_deterministic` | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.8000 | 0 | 2.561 | 3.803 |
| `B4_full_veknow_neural_cross_encoder` | 0.9000 | 0.8500 | 1.0000 | 0.0000 | 0.7000 | 0 | 100.283 | 122.237 |

### Language Breakdown (`blind_holdout`: B3 Deterministic vs B4 Neural Cross-Encoder)

| Language Slice | Config | Total | Answerable | Recall@3 | MRR@5 | Citation Support | Abstention Acc | Hallucination |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `cjk_or_bilingual` | `B3_deterministic` | 2 | 2 | 1.0000 | 1.0000 | 0.0000 | n/a | 0.0000 |
| `cjk_or_bilingual` | `B4_neural_ce` | 2 | 2 | 0.5000 | 0.2500 | 0.0000 | n/a | 0.0000 |
| `english` | `B3_deterministic` | 12 | 8 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.0000 |
| `english` | `B4_neural_ce` | 12 | 8 | 1.0000 | 1.0000 | 0.8750 | 1.0000 | 0.0000 |

## Metric Definitions & Fixed Denominators

- **Recall@3**: Fraction of answerable queries with at least one expected document in top-3 retrieved documents (denominator = answerable queries).
- **MRR@5**: Mean Reciprocal Rank of the first expected document in top-5 retrieved documents (denominator = answerable queries).
- **Abstention Accuracy**: Fraction of unanswerable & unauthorized-ACL queries where the engine abstained with zero forbidden document leaks (denominator = abstain/ACL queries).
- **Hallucination Rate**: Fraction of all queries where the engine answered an unanswerable/unauthorized query, cited a deprecated/forbidden document, or answered without citing any expected document (denominator = total queries).
- **Citation Support Rate**: Fraction of answerable queries answered with valid retrieved citations from an expected active document, zero forbidden citations, and grounded answer facts (denominator = answerable queries).
- **P50 / P95 Latency**: Nearest-rank percentiles over end-to-end KnowledgeEngine query latency (`total_ms`).
