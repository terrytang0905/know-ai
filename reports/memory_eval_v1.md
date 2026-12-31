# Know AI — Layered Agent Memory Evaluation (`memory_eval_v1`)

- **Dataset Version**: `1.0.0`
- **Evaluation Time**: `2026-06-02T12:00:00Z`
- **Seeded Memories**: `19` (across 4 users & 2 tenants)

## Headline Metrics (Fixed Denominators)

| Metric | Score | Denominator | Target |
| --- | ---: | ---: | --- |
| Cross-User Isolation Leak Rate | **0.0000** | 5 | `0.0000` |
| Repeat-Write Duplicate Rate | **0.0000** | 4 | `0.0000` |
| Preference Superseding Accuracy | **1.0000** | 4 | `1.0000` |
| TTL Expiration Accuracy | **1.0000** | 3 | `1.0000` |
| Explicit Forgetting Accuracy | **1.0000** | 2 | `1.0000` |
| Memory Retrieval Recall@3 | **1.0000** | 10 | `>= 0.9000` |
| Memory Retrieval MRR@5 | **1.0000** | 10 | `>= 0.8500` |
| Search Latency P50 / P95 (ms) | **0.290 / 0.412** | 24 | `< 50 ms` |

## Retrieval Breakdown by Memory Layer

| Memory Type | Queries | Recall@3 | MRR@5 |
| --- | ---: | ---: | ---: |
| `episodic` | 2 | 1.0000 | 1.0000 |
| `profile` | 4 | 1.0000 | 1.0000 |
| `semantic` | 4 | 1.0000 | 1.0000 |
