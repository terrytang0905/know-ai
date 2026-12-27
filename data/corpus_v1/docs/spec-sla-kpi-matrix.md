# Core Services SLA and Latency Matrix

## Production Service Level Objectives
The table below specifies binding availability, latency, throughput, and disaster-recovery objectives for Tier-1 and Tier-2 services.

| Service | Availability SLO | P50 Latency | P95 Latency | Max QPS | RPO | RTO |
| --- | --- | --- | --- | --- | --- | --- |
| OrderGateway | 99.99% | 18 ms | 45 ms | 12,000 | 0 seconds | 5 minutes |
| TokenVault | 99.995% | 9 ms | 25 ms | 20,000 | 0 seconds | 8 minutes |
| SearchRouter | 99.95% | 35 ms | 110 ms | 4,500 | 60 seconds | 10 minutes |
| KnowledgeEngine | 99.95% | 65 ms | 180 ms | 1,800 | 5 minutes | 15 minutes |
| LedgerSyncService | 99.90% | 40 ms | 140 ms | 6,000 | 10 seconds | 15 minutes |

## Error Budget Policy
When a service consumes more than 50% of its 30-day error budget, non-emergency feature deployments freeze until reliability burn rate returns below 1.0x.
