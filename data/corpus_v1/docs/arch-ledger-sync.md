# LedgerSyncService Incremental CDC Spec

## Overview
LedgerSyncService (账本同步服务, alias `LSS`) captures incremental state mutations from transactional databases and enterprise document connectors, publishing ordered `UPSERT`, `DELETE`, and `REINDEX` envelopes.

- Belongs-To: Team-Data-Infra
- Depends-On: KafkaEventMesh
- Requires: ReconciliationDaemon

## Idempotent Delivery & Optimistic Locking
Events are deduplicated by the composite key `(doc_id, content_hash, op)`. When an out-of-order writer submits a stale version vector, LedgerSyncService rejects the write with `ERR_SYNC_409` (Optimistic Version Conflict) and queues a delta check. If the downstream indexer does not acknowledge within 5 seconds, the worker raises `ERR_SYNC_504` and routes the message to the Dead Letter Queue after 3 exponential backoff retries.
