---
name: failed-deploys
description: Playbook for failed releases and rollbacks (CodePipeline or CodeBuild failures, CodeDeploy rollbacks, ECS circuit breaker, failed GitHub Actions runs, CloudFormation rollbacks, Terraform errors and drift). Find the first error and say what is running now.
title: Find why a release failed
summary: When a release fails or rolls back, finds the first error and says which version is running now.
group: Delivery
acts: suggests
---

# Failed releases and rollbacks

1. **What runs now?** Say first whether production is on the old version, the
   new one, or half-way (some tasks, instances or stacks updated). That decides
   how urgent it is.
2. **Find the first error, not the last.** Later failures are usually the
   cascade.
   - CodePipeline: the failed stage and action; for CodeBuild the first failing
     command in the build log.
   - CodeDeploy: the deployment and the lifecycle event that failed
     (`ApplicationStart`, `ValidateService`, ...), and the alarm that started an
     automatic rollback.
   - ECS: service events and a deployment circuit breaker rollback; then use the
     crash-loops playbook if you have it; otherwise read the stopped tasks and
     their stopped reasons.
   - GitHub Actions, for a linked project: the failed job and its first failing
     step.
   - CloudFormation: the first `CREATE_FAILED` or `UPDATE_FAILED` event and its
     reason. `UPDATE_ROLLBACK_FAILED` needs a person to continue the rollback.
   - Terraform: the first error in the plan or apply log, a held state lock, and
     "already exists" errors.
3. **Usual causes.** A permission the pipeline role lacks (`AccessDenied` in
   CloudTrail), a service quota, an image tag that does not exist, a missing
   secret or parameter, health checks failing on the new version, or a change
   that replaces a resource.
4. **Drift.** A change made in the console since the last release shows as
   CloudFormation drift or as an unexpected difference in the Terraform plan.
   Name the resource and the attribute.
5. **Do not re-run, approve, roll back or edit stacks yourself.** Recommend: the
   fix as a change in code (file, current value, new value), then whether to
   re-run or roll back, and to which version.
6. **Report** to the owner of the pipeline: what runs now, the first error, the
   cause with evidence, and the fix.
