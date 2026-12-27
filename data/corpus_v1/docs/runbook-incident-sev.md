# Incident Severity & Escalation Matrix

## Severity Classification Table
All production incidents across Acme Cloud services must be triaged using the official severity table below.

| Severity | Customer Impact | Ack SLA | Status Update Cadence | Incident Commander | Postmortem Deadline |
| --- | --- | --- | --- | --- | --- |
| SEV-1 | Critical outage or active security breach affecting >10% tenants | 5 minutes | Every 15 minutes | VP Engineering On-Call | 24 hours |
| SEV-2 | Degraded core service or single-region failover required | 15 minutes | Every 30 minutes | Staff SRE On-Call | 48 hours |
| SEV-3 | Minor feature impairment with documented workaround | 2 hours | Every 4 hours | Service Team Lead | 5 business days |
| SEV-4 | Cosmetic issue or non-urgent alert noise | 1 business day | Daily | Primary Engineer | Optional |

## Mandatory Escalation Rules
Any incident involving `ERR_HSM_901` or suspected cross-tenant ACL leakage is automatically upgraded to `SEV-1` regardless of affected tenant count.
