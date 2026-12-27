# SearchRouter Gateway Architecture

## Overview
SearchRouter (检索路由网关, alias `SRG`) is the Go-based external API gateway handling authentication, multi-tenant ACL validation, latency tracking (P50/P95), and request routing to the Knowledge Engine.

- Belongs-To: Team-AI-Platform
- Depends-On: KnowledgeEngine, TokenVault

## Access Control Enforcement
Before forwarding any query to `/internal/query`, SearchRouter validates the caller's `tenant_id` and non-empty `acl_scopes` claims against TokenVault's signed OIDC token. Cross-tenant requests are rejected with HTTP 403 at the gateway boundary and never touch retrieval indexes.

## Latency Instrumentation
SearchRouter tracks end-to-end gateway latency alongside downstream per-stage retrieval telemetry (`bm25_ms`, `vector_ms`, `graph_ms`, `fusion_ms`, `rerank_ms`) via `/v1/metrics`.
