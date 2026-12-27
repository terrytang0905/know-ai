# KafkaEventMesh Streaming Backbone

## Overview
KafkaEventMesh (事件总线, alias `KEM`) is the multi-tenant streaming transport carrying change events for synchronization pipelines and audit streams.

- Belongs-To: Team-Data-Infra
- Requires: SchemaRegistry

## Partitioning & Dead Letter Retention
Topic `know_ai.sync.events` uses 24 partitions keyed strictly by `doc_id` so per-document updates preserve FIFO order. Failed envelopes land in `know_ai.sync.dlq` with a 14-day retention window and must conform to Avro schemas registered in `SchemaRegistry` (`SR-Avro`) before replay is permitted.
