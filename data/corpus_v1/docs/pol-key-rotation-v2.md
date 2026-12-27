# Cryptographic Key Rotation Policy (KAI-POL-002)

## Encryption Key Rotation Interval
Policy `KAI-POL-002` (version v2.0, effective 2026-02-01) mandates that all KMS and `TokenVault` data encryption keys (DEKs) MUST be rotated every **90 days** automatically (密钥轮换周期为 90 天). This supersedes legacy v1.0 180-day schedules.

## Internal Service Authentication
Long-lived static API keys are strictly prohibited across all production and batch workloads. Services MUST authenticate using short-lived OIDC tokens issued by `TokenVault` with a maximum TTL of **15 minutes**.
