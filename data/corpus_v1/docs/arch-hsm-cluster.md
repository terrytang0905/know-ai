# HSMCluster Hardware Security Spec

## Overview
HSMCluster (硬件加密集群, alias `HSM-FIPS`) provides FIPS 140-3 Level 3 hardware cryptographic acceleration and tamper-responsive key storage across two availability zones (`us-east-1a` and `us-east-1b`).

- Belongs-To: Team-Hardware-Security
- Requires: DualCustodyCeremony

## Quorum and Firmware Governance
Root master key initialization, partition cloning, and emergency unsealing strictly require a 3-of-5 custodian quorum (`DualCustodyCeremony`) using physical smartcards. Firmware updates are staged sequentially on standby partitions during the Sunday 02:00 UTC maintenance window.

## Critical Hardware Errors
Code `ERR_HSM_901` indicates loss of active HSM quorum (fewer than 2 healthy appliances in the active zone). Recovery MUST follow the cold-standby activation runbook in `us-west-2`.
