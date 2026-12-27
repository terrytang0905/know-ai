# HSMCluster Quorum Failover Runbook

## Trigger Conditions
Execute this runbook immediately when `HSMCluster` alerts `ERR_HSM_901` (quorum loss) or `TokenVault` emits sustained `ERR_TVS_503` responses for more than 60 seconds.

- Belongs-To: Team-Hardware-Security

## DualCustodyCeremony Recovery Steps
1. Page at least 3 of the 5 designated hardware key custodians on the Hardware Security bridge.
2. Authenticate into the cold-standby HSM cluster in `us-west-2` using physical FIPS smartcards to complete the `DualCustodyCeremony` unseal quorum.
3. Flip the `TokenVault` PKCS#11 endpoint flag from `hsm-us-east-1` to `hsm-us-west-2` and verify unwrap health probes.

## Target Recovery Objective
The documented failover RTO for `HSMCluster` quorum restoration is **12 minutes** with zero key material loss (RPO = 0).
