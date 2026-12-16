---
name: scaling-and-quotas
description: Playbook for scaling that does not keep up (Auto Scaling group launch failures, ECS tasks that cannot be placed, pending pods, Lambda concurrency, service quotas and subnet IP addresses). Find the limit that stops it.
title: Check scaling and limits
summary: When capacity does not grow with demand, finds the setting or account limit that stops it.
group: Cost and capacity
acts: suggests
---

# Scaling and limits

1. **Did it try to scale?** Compare desired, running and maximum capacity over
   the incident. At its maximum: a setting. Desired above running: something
   refused the new capacity.
2. **Why was it refused?**
   - Auto Scaling group activity history: `InsufficientInstanceCapacity` (the
     zone has none of that type), `VcpuLimitExceeded` (a quota), launch template
     errors.
   - ECS service events: "unable to place a task" with the reason (CPU, memory,
     ports, network interfaces), and Application Auto Scaling activities.
   - EKS: pods pending with "Insufficient cpu" or "Insufficient memory", node
     group maximum, Cluster Autoscaler or Karpenter logs.
   - Subnets: `AvailableIpAddressCount` near zero stops new tasks, pods and
     instances.
   - Lambda: `ConcurrentExecutions` against reserved concurrency and the account
     limit.
3. **Scaling too slow?** The policy's metric, target and cooldowns, warm-up
   time, and how long a new instance or task takes to pass health checks.
4. **Quotas.** Usage against the quota in Service Quotas and the `AWS/Usage`
   metrics: EC2 vCPUs per instance family, Elastic IPs, network interfaces,
   NAT gateways, VPCs, API Gateway throttling. Say how close each is.
5. **Do not change capacity or request quotas yourself.** Recommend: the new
   maximum or policy (file, current value, new value), more instance types or
   zones, or the quota increase to request and its lead time.
6. **Report** to the owner of the service: what could not scale, the limit with
   evidence, the fix and its monthly cost.
