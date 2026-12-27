# OrderGateway Architecture Spec

## Overview
OrderGateway (订单网关, alias `OGW`) is the ingress edge service for enterprise payment and settlement orders. It validates incoming payload schemas, enforces per-merchant idempotency keys (`X-Idempotency-Key`), and seals sensitive cardholder tokens before dispatching events downstream.

- Belongs-To: Team-Payments-Core
- Depends-On: TokenVault, LedgerSyncService

## Rate Limiting and Error Codes
When a merchant exceeds its burst quota, OrderGateway immediately rejects the request with `ERR_ORD_429` and emits a `Retry-After: 5` header. Duplicate requests sharing an active `X-Idempotency-Key` within the 24-hour dedup window return the cached settlement receipt without creating a second ledger entry.

## Operational Integration
Every accepted order calls TokenVault over mTLS to obtain a sealed payment token before publishing a canonical order event to LedgerSyncService. If downstream signing latency exceeds 120 ms, OrderGateway trips its half-open circuit breaker for 15 seconds.
