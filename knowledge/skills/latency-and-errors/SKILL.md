---
name: latency-and-errors
description: Playbook for latency and error-rate spikes (ALB or API Gateway 5xx, TargetResponseTime p99, dependency timeouts, errors after a deploy). Narrow the spike down to where it starts and why.
title: Explain slow responses and errors
summary: When responses get slow or errors jump, narrows it down to the part that fails and what changed.
group: Investigate
acts: suggests
---

# Latency and error-rate spikes

1. **Measure the impact.** Error rate is 5xx divided by requests, not the 5xx
   count alone. Use p99 and p50 of `TargetResponseTime` or API Gateway
   `Latency`, not the average. Say since when and how many requests failed.
2. **Who answered with the error?**
   - ALB `HTTPCode_Target_5XX_Count`: the application answered 5xx; read its logs.
   - ALB `HTTPCode_ELB_5XX_Count`: the load balancer did. 502 is a target closing
     the connection (keep-alive shorter than the ALB idle timeout, a crash),
     503 is a target group with no registered targets (or none in an enabled
     zone), 504 is a target slower than the idle timeout. When every target is
     unhealthy the ALB fails open and still sends them traffic, so a deploy that
     left the target group empty shows as 503, not as failed health checks.
   - API Gateway: `IntegrationLatency` close to `Latency` means the backend is
     slow; a 504 at the integration timeout (29 seconds by default on REST APIs,
     where it can be raised; 30 seconds on HTTP APIs) is the backend too slow.
3. **Narrow it down.** One target, one availability zone, one route or all of
   them? Split the metrics by target group, zone and path in the access logs if
   they are on. Traces (X-Ray or Application Signals), where enabled, show the
   slow span.
4. **Dependencies.** Database latency and connections, downstream APIs, DNS,
   and connection pool waits in the application logs. A dependency timeout
   longer than the caller's timeout turns slowness into errors.
5. **Recent changes.** Deploys, feature flags, configuration and scaling events
   in the hour before. Name the change that lines up, with the evidence.
6. **Do not roll back or change settings yourself.** Recommend the mitigation
   (roll back to the named release, scale out) and the lasting fix: timeouts,
   retries with backoff, keep-alive settings, or the code change (file, current
   value, new value).
7. **Report** to the owner of the service: impact, where it starts, the cause
   with evidence, the mitigation now and the lasting fix.
