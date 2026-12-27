# Sync Pipeline & DLQ Remediation Runbook

## Scope
Operational remediation steps for synchronization errors in `LedgerSyncService` and `KafkaEventMesh`, owned by `Team-Data-Infra`.

## Remediating ERR_SYNC_409 (Optimistic Version Conflict)
1. Inspect the conflicting envelope in `know_ai.sync.dlq` using `knowctl dlq inspect --code ERR_SYNC_409`.
2. Do NOT blindly force-replay stale payloads. Trigger an on-demand inventory diff via `POST /v1/sync/reconcile` so `ReconciliationDaemon` publishes the authoritative latest `content_hash`.
3. Verify zero remaining drift in `/v1/metrics`.

## Remediating ERR_SYNC_504 (Downstream Engine Timeout)
1. Check KnowledgeEngine `/healthz` and Qdrant write latency.
2. Once downstream P95 latency drops below 200 ms, replay quarantined events with `knowctl dlq replay --topic know_ai.sync.dlq --max-rate 50`.

## Remediating ERR_DLQ_999 (Poison Pill Quarantine)
Malformatted UTF-8 or corrupted envelopes that fail schema validation are tagged `ERR_DLQ_999`. Escalate to the upstream connector owner and archive the payload after ticket sign-off; never auto-replay `ERR_DLQ_999`.
