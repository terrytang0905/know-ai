# Enterprise Tenant Quotas and Rate Limits

## Plan Tier Limits Table
Default tenant isolation quotas enforced by `SearchRouter` and `LedgerSyncService`:

| Plan Tier | Max Documents | Sync Throughput | Concurrent Queries | Vector Retention | Dedicated HSM Partition |
| --- | --- | --- | --- | --- | --- |
| Starter | 25,000 | 50 docs/sec | 20 QPS | 30 days | No |
| Business | 250,000 | 250 docs/sec | 100 QPS | 90 days | No |
| Enterprise | 2,500,000 | 1,200 docs/sec | 500 QPS | 365 days | Optional |
| Dedicated | 20,000,000 | 5,000 docs/sec | 2,500 QPS | 730 days | Included |

## Quota Exception Process
Quota increases above the Enterprise ceiling require capacity sign-off from `Team-AI-Platform` and `Team-Data-Infra` 5 business days prior to rollout.
