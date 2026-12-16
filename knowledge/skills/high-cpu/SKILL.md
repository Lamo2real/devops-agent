---
name: high-cpu
description: Playbook for high CPU and throttling (CPUUtilization alarms, CPU credits at zero on T instances, CPU throttled containers, Lambda throttles). Find what uses the CPU or what limits it and recommend the fix.
title: Look into high CPU and throttling
summary: When servers or containers run hot or get slowed down, finds what uses the CPU or what holds it back.
group: Servers and containers
acts: suggests
---

# High CPU and throttling

1. **Busy or held back?** Both look slow from outside.
   - EC2: `CPUUtilization`. On T instances check the credit specification
     first. In standard mode a `CPUCreditBalance` of zero pins the instance to
     its baseline (a flat line, for example 20% on t3.small). In unlimited mode,
     the default for t3, t3a and t4g, it keeps bursting and is billed instead:
     `CPUSurplusCreditsCharged` shows the extra cost. RDS db.t3 and db.t4g work
     the same way.
     `cpu_usage_steal` from the CloudWatch agent shows a noisy host.
   - ECS: service `CPUUtilization` against the task's CPU units. A container at
     its hard CPU limit is throttled even when the host is idle.
   - EKS: Container Insights `pod_cpu_utilization_over_pod_limit`; CPU limits
     throttle pods before the node is full.
   - Lambda: `Throttles` are refused invocations, not CPU. Compare
     `ConcurrentExecutions` with reserved concurrency and the account limit. CPU
     in Lambda grows with the memory setting.
2. **Find the cause.** Compare with request count and the deploy history.
   - Load: CPU follows traffic. A capacity question.
   - A change: CPU stepped up at a deploy with the same traffic (a hot loop, a
     regular expression, a query per item). Name the commit.
   - Retries: a failing dependency makes clients retry and multiplies work.
   - Memory: garbage collection under memory pressure shows up as CPU. Use the
     memory-pressure playbook if you have it; otherwise check memory use and
     garbage collection logs.
   - Unknown processes or outbound traffic nobody expects can be crypto mining:
     stop and escalate as a security incident.
3. **Do not resize, restart or scale anything yourself.** Recommend: scale out or
   up with the cost, a non-burstable instance type for steady load, a higher
   reserved concurrency, or the code change (file, current value, new value).
4. **Report** to the owner of the service: what is hot or held back, since when,
   the cause with evidence, the fix and its monthly cost.
