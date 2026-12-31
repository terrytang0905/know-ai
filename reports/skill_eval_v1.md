# Know AI — Skill Routing & Unified Context Assembly Evaluation (`skill_eval_v1`)

- **Dataset Version**: `1.0.0`
- **Registered Skills**: `8` (spanning `public`, `engineering`, `security`, `support`, `exec-confidential`)

## Headline Metrics (Fixed Denominators)

| Metric | Score | Denominator | Target |
| --- | ---: | ---: | --- |
| Skill Top-1 Routing Accuracy | **1.0000** | 10 | `>= 0.9000` |
| Skill Top-3 Routing Accuracy | **1.0000** | 10 | `>= 0.9500` |
| Out-of-Scope Skill Abstention Accuracy | **1.0000** | 4 | `1.0000` |
| Unauthorized ACL Skill Leak Rate | **0.0000** | 4 | `0.0000` |
| Repeat Registration Duplicate Rate | **0.0000** | 4 | `0.0000` |
| Context Assembly Token Budget Compliance | **1.0000** | 3 | `1.0000` |
| Context Assembly Cross-User / ACL Leaks | **0** | 3 | `0` |
| Skill Routing Latency P50 / P95 (ms) | **0.299 / 0.486** | 18 | `< 50 ms` |
| Context Assembly Latency P50 / P95 (ms) | **3.308 / 4.859** | 3 | `< 100 ms` |
