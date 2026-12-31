# Know AI Wave 2B — Golden Dataset Ablation Report (v3: B0..B7 with Multilingual E5 + Neural Cross-Encoder)

- **Generated (UTC)**: `2026-12-31T07:56:28.118647+00:00`
- **Corpus Version**: `1.0.0` (`21` docs, `53` chunks, `52` entities, `26` edges)
- **Golden Dataset Version**: `1.0.0` (strictly separated `dev_regression` and `blind_holdout`)
- **Lifecycle Governance**: `{'active': 17, 'deprecated': 2, 'conflicted': 2}`
- **Neural Cross-Encoder (`B4`, `B7`)**: `cross-encoder/ms-marco-MiniLM-L-6-v2` (sigmoid-normalized logits, CPU inference, warmed up before timing)
- **Semantic Bilingual Embedder (`B5..B7`)**: `intfloat/multilingual-e5-small` (`384`-dim, E5 `query:`/`passage:` prefixes, L2-normalized, CPU inference, warmed up before timing)

## Split: `dev_regression` (Total=21, Answerable=15, Abstain/ACL=6)

| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0_vector_only` | 1.0000 | 0.9333 | 0.0000 | 0.4286 | 0.6667 | 0 | 0.995 | 1.117 |
| `B1_hybrid_bm25_vector` | 1.0000 | 0.9333 | 0.0000 | 0.4286 | 0.7333 | 0 | 1.096 | 1.262 |
| `B2_hybrid_bm25_vector_graph` | 1.0000 | 0.8667 | 0.0000 | 0.4286 | 0.6667 | 0 | 1.371 | 2.815 |
| `B3_full_veknow_deterministic` | 1.0000 | 0.9556 | 1.0000 | 0.0000 | 0.8667 | 0 | 2.479 | 4.179 |
| `B4_full_veknow_neural_cross_encoder` | 1.0000 | 0.9333 | 1.0000 | 0.0000 | 0.8000 | 0 | 115.890 | 187.964 |
| `B5_semantic_e5_vector_only` | 0.9333 | 0.8333 | 0.0000 | 0.4762 | 0.6667 | 0 | 8.119 | 9.331 |
| `B6_full_veknow_semantic_e5_hybrid` | 0.9333 | 0.9500 | 1.0000 | 0.0476 | 0.8000 | 0 | 10.132 | 12.564 |
| `B7_full_veknow_semantic_e5_neural_ce` | 1.0000 | 0.9333 | 1.0000 | 0.0000 | 0.8000 | 0 | 140.392 | 164.392 |

### Language Breakdown (`dev_regression`)

| Language Slice | Config | Total | Answerable | Recall@3 | MRR@5 | Citation Support | Abstention Acc | Hallucination |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `cjk_or_bilingual` | `B0_det_vec` | 2 | 2 | 1.0000 | 1.0000 | 0.5000 | n/a | 0.0000 |
| `cjk_or_bilingual` | `B3_det_full` | 2 | 2 | 1.0000 | 0.6666 | 0.5000 | n/a | 0.0000 |
| `cjk_or_bilingual` | `B4_det_ce` | 2 | 2 | 1.0000 | 0.5000 | 0.0000 | n/a | 0.0000 |
| `cjk_or_bilingual` | `B5_e5_vec` | 2 | 2 | 0.5000 | 0.5000 | 0.0000 | n/a | 0.5000 |
| `cjk_or_bilingual` | `B6_e5_hybrid` | 2 | 2 | 0.5000 | 0.6250 | 0.0000 | n/a | 0.5000 |
| `cjk_or_bilingual` | `B7_e5_ce` | 2 | 2 | 1.0000 | 0.5000 | 0.0000 | n/a | 0.0000 |
| `english` | `B0_det_vec` | 19 | 13 | 1.0000 | 0.9231 | 0.6923 | 0.0000 | 0.4737 |
| `english` | `B3_det_full` | 19 | 13 | 1.0000 | 1.0000 | 0.9231 | 1.0000 | 0.0000 |
| `english` | `B4_det_ce` | 19 | 13 | 1.0000 | 1.0000 | 0.9231 | 1.0000 | 0.0000 |
| `english` | `B5_e5_vec` | 19 | 13 | 1.0000 | 0.8846 | 0.7692 | 0.0000 | 0.4737 |
| `english` | `B6_e5_hybrid` | 19 | 13 | 1.0000 | 1.0000 | 0.9231 | 1.0000 | 0.0000 |
| `english` | `B7_e5_ce` | 19 | 13 | 1.0000 | 1.0000 | 0.9231 | 1.0000 | 0.0000 |

## Split: `blind_holdout` (Total=14, Answerable=10, Abstain/ACL=4)

| Configuration | Recall@3 | MRR@5 | Abstention Acc | Hallucination Rate | Citation Support | ACL Leaks | P50 (ms) | P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0_vector_only` | 0.9000 | 0.8500 | 0.0000 | 0.4286 | 0.8000 | 0 | 0.960 | 8.231 |
| `B1_hybrid_bm25_vector` | 1.0000 | 1.0000 | 0.0000 | 0.4286 | 0.7000 | 0 | 1.070 | 1.191 |
| `B2_hybrid_bm25_vector_graph` | 1.0000 | 0.9500 | 0.0000 | 0.4286 | 0.6000 | 0 | 1.436 | 2.665 |
| `B3_full_veknow_deterministic` | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.8000 | 0 | 2.624 | 3.917 |
| `B4_full_veknow_neural_cross_encoder` | 0.9000 | 0.8500 | 1.0000 | 0.0000 | 0.7000 | 0 | 111.214 | 134.977 |
| `B5_semantic_e5_vector_only` | 1.0000 | 0.9000 | 0.0000 | 0.4286 | 0.7000 | 0 | 7.551 | 8.676 |
| `B6_full_veknow_semantic_e5_hybrid` | 1.0000 | 0.9000 | 1.0000 | 0.0000 | 0.8000 | 0 | 9.344 | 11.471 |
| `B7_full_veknow_semantic_e5_neural_ce` | 0.9000 | 0.8333 | 1.0000 | 0.0000 | 0.7000 | 0 | 127.990 | 139.521 |

### Language Breakdown (`blind_holdout`)

| Language Slice | Config | Total | Answerable | Recall@3 | MRR@5 | Citation Support | Abstention Acc | Hallucination |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `cjk_or_bilingual` | `B0_det_vec` | 2 | 2 | 0.5000 | 0.5000 | 0.5000 | n/a | 0.5000 |
| `cjk_or_bilingual` | `B3_det_full` | 2 | 2 | 1.0000 | 1.0000 | 0.0000 | n/a | 0.0000 |
| `cjk_or_bilingual` | `B4_det_ce` | 2 | 2 | 0.5000 | 0.2500 | 0.0000 | n/a | 0.0000 |
| `cjk_or_bilingual` | `B5_e5_vec` | 2 | 2 | 1.0000 | 0.7500 | 0.0000 | n/a | 0.5000 |
| `cjk_or_bilingual` | `B6_e5_hybrid` | 2 | 2 | 1.0000 | 0.7500 | 0.0000 | n/a | 0.0000 |
| `cjk_or_bilingual` | `B7_e5_ce` | 2 | 2 | 0.5000 | 0.1666 | 0.0000 | n/a | 0.0000 |
| `english` | `B0_det_vec` | 12 | 8 | 1.0000 | 0.9375 | 0.8750 | 0.0000 | 0.4167 |
| `english` | `B3_det_full` | 12 | 8 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.0000 |
| `english` | `B4_det_ce` | 12 | 8 | 1.0000 | 1.0000 | 0.8750 | 1.0000 | 0.0000 |
| `english` | `B5_e5_vec` | 12 | 8 | 1.0000 | 0.9375 | 0.8750 | 0.0000 | 0.4167 |
| `english` | `B6_e5_hybrid` | 12 | 8 | 1.0000 | 0.9375 | 1.0000 | 1.0000 | 0.0000 |
| `english` | `B7_e5_ce` | 12 | 8 | 1.0000 | 1.0000 | 0.8750 | 1.0000 | 0.0000 |

## Metric Definitions & Fixed Denominators

- **Recall@3**: Fraction of answerable queries with at least one expected document in top-3 retrieved documents (denominator = answerable queries).
- **MRR@5**: Mean Reciprocal Rank of the first expected document in top-5 retrieved documents (denominator = answerable queries).
- **Abstention Accuracy**: Fraction of unanswerable & unauthorized-ACL queries where the engine abstained with zero forbidden document leaks (denominator = abstain/ACL queries).
- **Hallucination Rate**: Fraction of all queries where the engine answered an unanswerable/unauthorized query, cited a deprecated/forbidden document, or answered without citing any expected document (denominator = total queries).
- **Citation Support Rate**: Fraction of answerable queries answered with valid retrieved citations from an expected active document, zero forbidden citations, and grounded answer facts (denominator = answerable queries).
- **P50 / P95 Latency**: Nearest-rank percentiles over end-to-end KnowledgeEngine query latency (`total_ms`).
