---
name: database-health
description: Playbook for database trouble (RDS or Aurora CPU, connections, storage, replica lag, slow queries, locks, DynamoDB throttling). Find the limit that is hit and what drives it, without touching data.
title: Check database health
summary: When a database is slow, full or refusing work, finds the limit it hits and what drives it.
group: Data and queues
acts: suggests
---

# Database health

1. **Which limit is hit?** For RDS and Aurora check, over 24 hours and 7 days:
   - `CPUUtilization`, and `CPUCreditBalance` on db.t classes.
   - `DatabaseConnections` against `max_connections` of the parameter group.
   - `FreeableMemory`, `FreeStorageSpace` (and whether storage autoscaling is
     on), `DiskQueueDepth`, `ReadLatency` and `WriteLatency`, `BurstBalance` on gp2.
   - `ReplicaLag` or `AuroraReplicaLag` when readers serve stale data.
2. **What drives it?** CloudWatch Database Insights or Performance Insights,
   where enabled: the top SQL by load
   and the wait events (`Lock` waits for blocking, `IO` waits for reads that miss
   memory, `CPU`). Slow query or error logs, if exported to CloudWatch Logs.
   For PostgreSQL also long transactions and `MaximumUsedTransactionIDs`
   (vacuum held back).
3. **Connections.** A jump right after a deploy or scale-out is usually pool
   size times the number of tasks or pods. Compare with the release and the
   task count; RDS Proxy or a smaller pool is the fix.
4. **DynamoDB.** `ReadThrottleEvents`, `WriteThrottleEvents` and
   `ThrottledRequests` per table and index, provisioned against consumed
   capacity, auto scaling limits, and a hot key (Contributor Insights, if on).
5. **Never change data or sessions.** Do not run writing queries, kill sessions,
   fail over, reboot, or change parameters yourself. Recommend: the index or
   query change (file and the new statement), the parameter and its new value,
   or the bigger class with its monthly cost.
6. **Report** to the owner of the database: the limit hit, since when, the top
   query or cause with evidence, the fix and its cost.
