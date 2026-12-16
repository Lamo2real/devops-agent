---
name: cost-spikes
description: Playbook for cost spikes and waste (Cost Anomaly Detection alerts, a bill higher than last month, NAT gateway data processing, idle or forgotten resources). Find what costs more, why, and what it would save to fix.
title: Explain cost spikes
summary: When the bill jumps, finds which service and usage costs more, why, and what fixing it would save.
group: Cost and capacity
acts: suggests
---

# Cost spikes and waste

1. **Narrow it down.** In Cost Explorer, daily: by service, then usage type,
   then account, region and tags. Cost Anomaly Detection names a root cause when
   it found one. Cost data lags by up to a day: say so.
2. **Match it to an event.** A deploy, a new environment, a traffic change, a
   load test or a batch job that started on the day the cost jumped.
3. **Usual causes.**
   - NAT gateway data processing (`NatGateway-Bytes`): traffic to S3 or DynamoDB
     that a gateway endpoint would carry for free, or image pulls through NAT.
   - Data transfer between availability zones or regions.
   - CloudWatch Logs ingestion after debug logging was turned on.
   - A function calling itself in a loop, or retries without a limit.
   - Idle resources: unattached EBS volumes, old snapshots, unused Elastic IPs,
     load balancers without targets, oversized or idle databases and instances.
4. **Never stop, resize or delete anything yourself.** Recommend each fix with
   its monthly saving and its risk, the biggest first, as a change in code when
   the resource is managed there (file, current value, new value).
5. **Report** to the owner of the account or the service: what costs more, since
   when, why, and the fixes with savings.
