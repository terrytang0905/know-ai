# ReconciliationDaemon Drift Repair Spec

## Overview
ReconciliationDaemon (一致性对账守护进程, alias `RCD`) runs hourly inventory comparisons between upstream source snapshots and the indexed knowledge store to heal silent sync drift.

- Belongs-To: Team-Data-Infra
- Depends-On: KafkaEventMesh

## Drift Classification & Zero-Duplicate Guarantee
The reconciler classifies discrepancies into three exact states:
- `MISSING`: present in source inventory but absent in index -> emits compensating `UPSERT`.
- `STALE_HASH`: present in both but `content_hash` differs -> emits compensating `UPSERT`.
- `ORPHAN_DELETE`: absent in source inventory but present in index -> emits compensating `DELETE`.

Because every compensating event carries `(doc_id, content_hash, op)` idempotency metadata, running reconciliation twice against an unchanged snapshot guarantees **0 duplicate writes** on the second pass.
