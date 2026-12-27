# Cryptographic Key Rotation Policy (Legacy v1.0)

## Encryption Key Rotation Interval (Legacy)
Under legacy policy v1.0 (effective 2023-06-01), TLS certificates and KMS data encryption keys (DEKs) must be rotated every **180 days**.

## Internal Batch Authentication (Legacy)
Under legacy policy v1.0, long-lived static API keys are permitted for internal batch pipelines when stored in environment variables.
