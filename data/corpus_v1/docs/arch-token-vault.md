# TokenVault Cryptography Architecture

## Overview
TokenVault (令牌金库, alias `TVS`) issues, rotates, and verifies format-preserving payment tokens and short-lived internal service credentials. It isolates raw cryptographic operations from application services.

- Belongs-To: Team-Security-Infra
- Requires: HSMCluster
- Depends-On: AuditTrailBus

## Envelope Encryption & Sealing
TokenVault never stores master wrapping keys in software memory. Every data encryption key (DEK) is wrapped by the root KEK hosted inside `HSMCluster` over PKCS#11. Every unwrap event emits an immutable tamper-evident record to `AuditTrailBus`.

## Failure Modes
If the hardware security backend becomes unreachable or loses quorum, TokenVault returns `ERR_TVS_503` (Vault Sealed) and refuses new decryption operations while continuing to validate cached public OIDC signatures for up to 5 minutes.
