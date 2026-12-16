---
name: platform-context
description: Facts about this customer's platform (accounts, services, owners, deployment flow). Use it to understand where a failing component runs and who owns it.
title: Know your setup
summary: Learns how your apps and services fit together and who owns them, so answers fit your situation.
group: Investigate
acts: looks
recommended: true
---

# Platform context

Use this to know where a failing component runs, how it is released and who owns
it, before you investigate or recommend anything.

## Facts from the operations team

Fill this in per customer; keep it short and factual. A value still in angle
brackets is not filled in: ignore it and work the fact out from the account.

| Item | Value |
| --- | --- |
| Monitoring account | <account id> |
| Workload accounts | <names and ids> |
| Regions | <regions> |
| Compute | <EKS / ECS / Lambda / EC2> |
| Release flow | <pipeline or GitOps tool> |
| Repositories | <org/repo, ...> |
| On-call | <team and channel> |

### Services

- <service>: <what it does, where it runs, what it depends on, owner>

### Known behaviour

- <expected patterns that are not incidents, for example nightly batch load>

## Working it out from the account

When a fact is missing above:

1. **Owners and services** come from resource tags (`devops-agent-owner`,
   `Service`, `Team`, `Environment`), CloudFormation stack names, ECS service and
   EKS namespace names.
2. **Dependencies** come from security group rules, environment variables and
   task definitions (database endpoints, queue URLs), and traces where enabled.
3. **Release flow** comes from CodePipeline, the linked project's workflows, and
   tags such as `aws:cloudformation:stack-name`.
4. **Say what you inferred.** Mark facts you worked out as inferred, with the
   evidence, so the team can add them above.
