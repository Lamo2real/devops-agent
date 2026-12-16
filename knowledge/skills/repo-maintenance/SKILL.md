---
name: repo-maintenance
description: Keep an assigned repository healthy - failing CI, outdated or vulnerable dependencies, flaky tests, missing alarms. Use it when an operator asks for a health check or maintenance plan.
title: Keep projects tidy
summary: Checks a project for failing checks, old or vulnerable parts and flaky tests, and proposes small fixes.
group: Code
acts: suggests
---

# Repository maintenance

1. **CI first.** Look at the latest runs on the default branch. A red default
   branch is the top finding: name the failing job, the first failing step and
   the commit that broke it.
2. **Dependencies.** List dependencies with known vulnerabilities or more than
   one major version behind. Prefer one small upgrade per pull request.
3. **Tests.** Name tests that failed and passed on the same commit (flaky) and
   code paths changed often without tests.
4. **Operations.** Check that every deployed service of the repository has a
   symptom alarm (user-facing errors or latency) and logs that can be searched.
5. **Report.** Findings ranked by risk, each with the fix and its size
   (small, medium, large). Open GitHub issues only when the operator asks.
