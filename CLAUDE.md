# Working on this repository

A Terraform template for customers. It runs entirely in each customer's own AWS account:
every CloudWatch alarm and chosen ServiceNow ticket becomes a "case", AWS Ops Agent (formerly
AWS DevOps Agent; the API and resource names keep the old name) investigates it, and operators
manage agents and cases in the crew room web app. **This repository is public, and so are its
CI logs.** Never put secrets, e-mail addresses or personal
details in code, commits, pull requests or log output.

## Where things are

| Part | Where |
| --- | --- |
| Crew room backend (one Lambda) | `src/devops_agent_lambdas/crew/` (`app.py` has the routes, `agents.py` the AWS calls) |
| Crew room page, plain JS modules, no build step | `src/devops_agent_lambdas/crew/web/` |
| Cases: every state change and queued message | `src/devops_agent_lambdas/cases.py`; only `desk.py` starts investigations and sends messages |
| Other tools (MCP servers): routes and rows / the client | `src/devops_agent_lambdas/crew/tools.py` / `src/devops_agent_lambdas/mcp.py` |
| Alarms, code fixes, disk fix, Slack, Teams, ServiceNow | `src/devops_agent_lambdas/*.py` |
| Alarms, code fixes, disk fix, Slack, Teams, ServiceNow, Jira | `src/devops_agent_lambdas/*.py` |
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
  request) and the disk fix (opt-in volumes, snapshot first) change anything. In ServiceNow
  only work notes are written, and only with `SERVICENOW_MODE=notes`; a person closes tickets.
- Other tools (MCP): only tools the server marks as read-only, with a key that can only read; fixes of
  such an agent are never merged automatically.
- AWS accounts, channels and other tools are connected once in Setup, then ticked on each agent. Optional
  setup steps never stand in the way of the first seven.
- Jira tickets are created and commented, never edited or closed; the desk does it, not the agent.
- Nothing may depend on a service run by the vendor.
- In the crew room, say "agent" (not "helper") and "project" for a repository. Short, plain
  sentences; no jargon, no exclamation marks. The default arrow cursor everywhere.
