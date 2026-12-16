---
name: pull-request-review
description: How to review a pull request on an assigned repository for deployment risk. Use it for every code change risk analysis and whenever an operator asks for a review.
title: Check changes before they go live
summary: Reads each proposed change and says whether it looks safe, risky or needs a closer look.
group: Code
acts: looks
recommended: true
---

# Pull request review

1. **Read the intent.** Title, description and linked issue. Say in one line
   what the change is meant to do; flag a mismatch with the diff.
2. **Find the blast radius.** Which services, infrastructure, IAM policies,
   alarms, schemas or public APIs does the diff touch? Infrastructure and
   permission changes rank above application code.
3. **Check the safety nets.** Tests added or changed for the new behaviour,
   alarms still covering the changed path, a rollback that works (database
   migrations must be backward compatible).
4. **Look for the classic failures.** Removed or renamed alarms, widened IAM
   (`*` actions or resources), secrets in code, missing timeouts and retries on
   new network calls, unbounded queries, breaking API changes.
5. **Recommend.** One of: block (with the exact reason and fix), proceed with
   caution (what to watch after deploy), or safe to release. Put each finding
   on the line it concerns, short and actionable.
