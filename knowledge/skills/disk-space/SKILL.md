---
name: disk-space
description: Playbook for disks running out of space (disk_used_percent alarms, "No space left on device", full volumes). Find what fills the disk and stop it, without deleting data the owner has not approved.
title: Handle full disks
summary: When a server runs out of disk space, finds what fills it and how to stop it, without deleting anything.
group: Servers and containers
acts: fixes
fix: grows tagged disks after taking a snapshot
---

# Disk running out of space

The disk remediation may already have acted when you start. It snapshots and
grows EBS volumes tagged `devops-agent-disk-auto-grow=true`, and tells the
owner (tag `devops-agent-owner`) either what it did or why it did not. Growing
buys time; your job is the cause.

1. **Check what already happened.** Look for a snapshot tagged
   `devops-agent-remediation` and a recent volume modification on the volume
   behind the alarm (instance and mount path are alarm dimensions). Say in your
   findings whether the disk was grown, to what size, and whether the alarm has
   cleared.
2. **Find what grew.** Compare `disk_used_percent` over 7 days: a steady slope
   (data growth, retention not set) or a step (a deploy, a batch job, a dump, a
   crash loop writing core files). Use the largest folders the remediation
   reported, and the logs of the services on the instance.
3. **Usual causes.** Application logs without rotation, debug logging left on,
   container images and stopped containers, package caches, temporary files of
   failed jobs, database files or WAL growth, backups written to the same disk.
4. **Never delete data yourself.** Recommend the cleanup (exact paths and the
   command) and the lasting fix (log rotation, retention, moving data to S3 or
   EFS, lifecycle rules). The owner decides.
5. **Not grown automatically?** Explain why (not tagged, at its size cap,
   last size change not finished yet, not on the last partition, no growpart on
   the server, not EBS, LVM, Windows) and what the owner can do now:
   free space, grow the volume by hand, or tag it so the agent may grow it next
   time.
6. **Report:** volume and mount, how full and how fast it grows, the cause,
   what was done, and the recommended permanent fix with its cost.
