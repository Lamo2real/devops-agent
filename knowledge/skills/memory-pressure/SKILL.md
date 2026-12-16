---
name: memory-pressure
description: Playbook for memory (RAM) running out (mem_used_percent or MemoryUtilization alarms, OOM kills, exit code 137, OOMKilled pods, Lambda out of memory, JVM or Node heap errors). Tell a leak from too little memory and recommend the fix.
title: Look into memory running out
summary: When servers, containers or functions run low on memory or get killed, finds out whether it is a leak or too little memory.
group: Servers and containers
acts: suggests
---

# Memory running out

1. **Find what was killed and when.** Name the instance, task, pod or function,
   the first kill and how many since.
   - EC2: `mem_used_percent` and `swap_used_percent` (namespace `CWAgent`). Without
     the CloudWatch agent there is no memory metric: say so. Kernel OOM kills show
     as "Out of memory: Killed process" in the system log if it is shipped to
     CloudWatch Logs.
   - ECS: service `MemoryUtilization`, and stopped tasks whose reason says
     `OutOfMemoryError`. Exit code 137 alone is any SIGKILL: count it as memory
     only with that reason or with memory at the task's hard limit. Otherwise
     it is a crash or a slow shutdown; use the crash-loops playbook if you have
     it, or read the stopped reason and the health checks.
   - EKS: pods whose last state is `OOMKilled`, and Container Insights
     `pod_memory_utilization_over_pod_limit`.
   - Lambda: `Max Memory Used` against the configured memory in the `REPORT`
     log lines, and "Runtime exited with error: signal: killed".
   - Runtimes: `java.lang.OutOfMemoryError` (heap or Metaspace) and
     "JavaScript heap out of memory" in the application logs.
2. **Leak or too small?** Compare memory over 7 days with traffic.
   - A leak climbs with uptime, not with load, drops at every restart and climbs
     again (a sawtooth). It often starts with a deploy: find the commit.
   - Too little memory follows traffic, sits at the limit during peaks, or
     started when a release added work, a cache or a bigger payload.
3. **Check the settings fit.** A JVM `-Xmx` or Node `--max-old-space-size` larger
   than the container limit gets the container killed before the runtime can
   collect garbage; keep the heap near 75% of the limit. Swap on a server hides
   pressure as slowness first.
4. **Do not restart or resize anything yourself.** Recommend: the code change
   for a leak (file, current value, new value), or the new memory size with
   headroom and its monthly cost, or a right-sized instance type.
5. **Report** to the owner of the service: what was killed, since when, leak or
   size with the evidence, the fix and its cost, and a missing memory alarm if
   there is none.
