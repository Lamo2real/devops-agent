---
name: backup-readiness
description: Playbook for checking that data can be restored (AWS Backup plans and failed jobs, RDS and Aurora backups, DynamoDB point-in-time recovery, S3 versioning, EBS snapshots, restore tests). Report what is not covered.
title: Check backups can be restored
summary: Checks that important data is backed up, recently and restorably, and lists what is not covered.
group: Data and queues
acts: looks
---

# Backup and restore readiness

1. **What should be covered?** Databases, tables, buckets and volumes in the
   monitoring account and its workload accounts, and the tags the backup plans
   select by.
2. **Is it covered?** Per resource, the newest restorable point:
   - AWS Backup: the plans and their selections, jobs that ended
     `FAILED`, `ABORTED`, `EXPIRED` or `PARTIAL` in the last 30 days, retention, copies to another region or
     account, and whether the vault is locked.
   - RDS and Aurora: backup retention (0 means none) and the latest restorable
     time.
   - DynamoDB: point-in-time recovery on or off.
   - S3: versioning, replication and lifecycle rules that would remove old
     versions.
   - EBS: snapshot policies (Data Lifecycle Manager or AWS Backup) and the age of
     the newest snapshot.
3. **Has a restore been tested?** Restore testing plans in AWS Backup and their
   results, or the date of the last restore anyone can show. Without one, say the
   restore time is unknown.
4. **Never delete or change recovery points, vaults, retention or plans, and
   never start a restore.** Recommend what to add or change.
5. **Report** to the owner of the data: a table of resources with their newest
   restorable point, the gaps ordered by risk, and the recommended fixes.
