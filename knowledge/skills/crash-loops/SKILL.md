---
name: crash-loops
description: Playbook for services that keep restarting or fail health checks (ECS tasks stopping, EKS CrashLoopBackOff or ImagePullBackOff, unhealthy ALB targets, Lambda errors and timeouts). Find the first failure and why.
title: Find why services keep restarting
summary: When containers keep restarting or fail their health checks, finds the first failure and why it happens.
group: Servers and containers
acts: suggests
---

# Restarts and failing health checks

1. **Read the first failure, not the latest.** Restarts repeat the same error;
   the first one after the change shows the cause.
   - ECS: stopped tasks, their `stoppedReason`, the container `exitCode` and
     `reason`. "Task failed ELB health checks" means the app ran but did not
     answer; `CannotPullContainerError` is the image or its access;
     `ResourceInitializationError` is often a secret or network; 1 is the
     application. Exit code 137 is SIGKILL: memory only when the stopped reason
     says `OutOfMemoryError: Container killed due to memory usage`, otherwise
     usually a container that ignored SIGTERM past `stopTimeout`, often after a
     failed health check. Service events show placement
     problems and a circuit breaker rollback.
   - EKS: pod events and last state. `CrashLoopBackOff` with the exit code,
     `ImagePullBackOff`, `CreateContainerConfigError` (a missing ConfigMap or
     Secret), and liveness probe failures.
   - Lambda: `Errors`, "Task timed out after" lines, init errors, and the dead
     letter queue or failure destination.
2. **Check the health check itself.** On the target group: `UnHealthyHostCount`,
   the target health reason (`Target.ResponseCodeMismatch`, `Target.Timeout`,
   `Target.FailedHealthChecks`), the path, port and success codes. A start-up
   slower than the ECS `healthCheckGracePeriodSeconds` or the Kubernetes
   probe delay is killed before it is ready.
3. **Change or dependency?** Started at a deploy: compare the new task
   definition, image tag, environment and secrets with the last good one.
   Started without one: a database, a rotated secret, an expired certificate,
   full disk or memory.
4. **Do not restart, roll back or edit services yourself.** Recommend the
   rollback target (the last good task definition revision or image tag) and
   the fix (file, current value, new value).
5. **Report** to the owner of the service: what restarts, since when, the first
   error, the cause with evidence, the rollback and the fix.
