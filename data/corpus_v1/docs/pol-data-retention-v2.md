# Enterprise Data Retention Policy (KAI-POL-001)

## Audit Log Retention
Policy `KAI-POL-001` (version v2.0, effective 2026-01-01) mandates that all production audit logs and `AuditTrailBus` records MUST be retained for **365 days** in immutable WORM (Write-Once-Read-Many) encrypted storage. This policy supersedes legacy v1.0 retention rules.

## PII Data Export Approval
Exporting any customer PII dataset outside the production VPC strictly requires **DPO (Data Protection Officer) + Legal dual sign-off** and must complete encrypted transfer logging within 72 hours. Single-manager approval is no longer permitted.
