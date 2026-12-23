# Working on this repository

A Terraform template sold as a license. It runs entirely in each customer's own AWS
account: CloudWatch alarms start investigations by AWS DevOps Agent (AWS also calls it
"AWS Ops Agent"), and operators manage agents in the crew room web app. **This repository
is public, and so are its CI logs.** Never put secrets, e-mail addresses or personal
details in code, commits, pull requests or log output.

## Where things are

| Part | Where |
| --- | --- |
| Crew room backend (one Lambda) | `src/devops_agent_lambdas/crew/` (`app.py` has the routes, `agents.py` the AWS calls) |
| Crew room page, plain JS modules, no build step | `src/devops_agent_lambdas/crew/web/` |
| Alarms, code fixes, disk fix, Slack | `src/devops_agent_lambdas/*.py` |
| Main stack (CI deploys it) / bootstrap (an AWS admin applies it) | `terraform/main` / `terraform/bootstrap` |
| Playbooks | `knowledge/skills/<name>/SKILL.md` |
| What customers receive | `starter/`, and the bundle made by `scripts/package_release.py` |
| Customer guide / reference | `docs/START-HERE.md` / `docs/ONBOARDING.md` |

## Commands

```bash
make test          # unit and Terraform tests, no AWS needed
make test-browser  # the crew room in a real browser (needs Google Chrome)
make crew-dev      # the crew room on http://localhost:8787 against a simulated AWS
```

## Rules

- Branch, pull request, merge on green, delete the branch. Merging to `main` deploys.
- Terraform and AWS changes run only in GitHub Actions. The one exception is
  `make bootstrap`, which an AWS administrator runs with MFA.
- A change to `terraform/bootstrap` makes every customer's admin run the bootstrap again
  before upgrading. Group such changes, and list them in the table in `docs/ONBOARDING.md`.
- Pushing a tag `vX.Y.Z` publishes to customers. Ask the owner first.
- A plan on an unchanged stack must say `No changes`. If AWS returns a value we don't send,
  send it or drop it; don't hide it with `ignore_changes`.
- Check AWS request and response shapes against the boto3 model (`devops-agent` client) or
  the current AWS documentation. The tests use fakes that accept whatever we assumed.
- Never use this repository as the one an agent manages, not even in examples or tests.
- When a button, message or step changes, update `docs/START-HERE.md` in the same pull request.

## Product decisions

- One agent per repository, one repository per agent. Each agent is its own Agent Space.
- Agents have read access. Only the fixer (allow-listed Terraform settings, through a pull
  request) and the disk fix (opt-in volumes, snapshot first) change anything.
- Nothing may depend on a service run by the vendor.
- In the crew room, say "agent" (not "helper") and "project" for a repository. Short, plain
  sentences; no jargon, no exclamation marks. The default arrow cursor everywhere.
