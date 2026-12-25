# Crew Room for AWS Ops Agent

Turns every CloudWatch alarm, and every ServiceNow ticket you choose, into a **case** that ends
fixed, with a person who knows what to do, or closed with a reason. The work is done by
[AWS Ops Agent (formerly AWS DevOps Agent)](https://docs.aws.amazon.com/devopsagent/latest/userguide/about-aws-devops-agent.html).
Everything runs in your own AWS account: managed services, small Python Lambda functions and
Terraform, set up with one file (`project.env`) and deployed by GitHub Actions. There are no
servers, and nothing runs at the vendor.

Independent product, not made or endorsed by AWS.

**Setting it up?** Follow [docs/START-HERE.md](docs/START-HERE.md): every step in order, with
what you should see and what to do if you don't. Settings, limits, rights and data are in
[docs/ONBOARDING.md](docs/ONBOARDING.md).

## What it does

1. An alarm goes off, or a ticket comes in. It becomes a case in the **crew room**, a web app.
2. The case goes to the **agent** of its project. A project is one GitHub repository, and each
   has one agent.
3. The agent looks into it. It can read the AWS account and the project's code, and change
   neither.
4. The team hears what happened in Slack, Microsoft Teams (Preview) or by e-mail: fixed, a fix
   to check, or what a person has to do.

The crew room runs in the browser, and as an app on phones, Mac, Windows and Linux
([Get the app](docs/START-HERE.md#get-the-app-optional)).

**What gets fixed automatically**

| Problem | What happens | Turned on with |
| --- | --- | --- |
| A disk is full | A snapshot, then the disk is made bigger. Only disks with the tag `devops-agent-disk-auto-grow=true` | `DISK_REMEDIATION_ENABLED` |
| A Terraform setting is too small: a disk, memory, a timeout, capacity ([the list](docs/ONBOARDING.md#code-fixes)) | A pull request that raises it. A person merges it, or it merges itself after your checks when both your admin and the project allow that | `CODE_FIXES_ENABLED`, `CODE_FIX_AUTO_MERGE` |

**What does not**

- Everything else, such as a mistake in the code, permissions, network rules, or a problem at a
  supplier. A person gets what the agent found and the next steps.
- Fixes for tickets never merge by themselves, and the agent never closes a ticket.
- Alarms from **other AWS accounts or Regions**. Only this account and this Region are read.
- Making alarms for your systems. It works with the alarms you have.
- On-call. It sends messages and one reminder. It does not phone or page anyone.

**Preview:** ServiceNow, Jira, Microsoft Teams, other tools and more AWS accounts are built from the official documentation and tested
against imitations. They are not yet proven on real customer systems.

Without the crew room (`CREW_ENABLED=false`) only alarms named `symptom-…` start an investigation,
in one main Agent Space, and people read the result in the operator web app of AWS.

```
CloudWatch alarm ──► Lambda alarm-trigger ──► case (DynamoDB) ◄── Lambda desk ◄── ServiceNow
                                                │                 (reads tickets every minute)
                                                ▼
         Lambda desk: starts the investigation, and sends every message to Slack, Teams,
                      e-mail and, if you want, the ticket
                                                │
                                                ▼
         AWS Ops Agent: one Agent Space for each project's agent
                                                │ done
                                                ▼
         Lambda fixer: a pull request, or a person gets the case

Disk alarm ──► Lambda disk-remediation ──► snapshot, bigger disk ──► the same case
Every hour ──► Lambda usage-guard ──► alarms about hours and limits ──► e-mail
```

## What gets created

| Stack | Resources | Purpose |
| --- | --- | --- |
| `terraform/bootstrap` (once per environment) | S3 state bucket (shared per project), GitHub OIDC provider (or reuse), two permissions boundaries, `<prefix>-github-deploy` and `<prefix>-github-plan` roles; with `ASSISTANT_ENABLED`, a private bucket for files sent to Help | Terraform state, guard rails and keyless CI deploys |
| `terraform/main` | Agent Space, monitoring account association, `DevOpsAgentRole-AgentSpace-*` (read only), `DevOpsAgentRole-WebappAdmin-*` (operator web app) | The agent itself |
| | GitHub registration (token mode) and one association per repository | Code access, only the listed repositories |
| | EventBridge rule, `alarm-trigger` Lambda, SQS DLQ | Alarms start investigations |
| | `usage-guard` Lambda, CloudWatch alarms, SNS topic | Cost and failure alerts |
| | AGENTS.md, skills, weekly report agent + trigger | Knowledge managed as code |
| | EKS access entries, extra account associations (optional) | Kubernetes and multi-account read access ([below](#kubernetes-and-other-accounts)) |
| | `crew` Lambda with a function URL, DynamoDB table, Cognito user pool, CloudFront distribution (optional) | Crew room (`CREW_ENABLED`, `CREW_CDN_ENABLED`) |
| | `desk` Lambda that runs every minute, and three alarms that watch it and the alert e-mail | Starts the investigations of cases, reads tickets, sends every message (`CREW_ENABLED`) |
| | `<prefix>-fn-slack` role for Amazon Q Developer in chat; the app creates one SNS topic and channel configuration per Slack channel | Messages in Slack (`CREW_ENABLED`) |
| | `disk-remediation` Lambda, two SSM documents, owners SNS topic, EventBridge rule | Full-disk fix (`DISK_REMEDIATION_ENABLED`) |
| | `fixer` Lambda and EventBridge rules (`CREW_ENABLED`); Secrets Manager secret `<prefix>-github-fixer` (`CODE_FIXES_ENABLED`) | The end of every investigation, the time limits of cases, and code fixes as pull requests |
| | `model` Lambda with its daily run, a read-only role and four alarms; with code fixes on also the `code-reader` Lambda | A named model for an agent: chat and fix drafts (`MODEL_CHOICE_ENABLED`) |
| `terraform/modules/secondary-account-role` | Read-only role in another account | Multi-account monitoring |

## Quick start

**Customers do not fork this repository.** They run a thin starter repository
that pins a published release and upgrades itself through pull requests
([Releases and the customer starter](#releases-and-the-customer-starter)). Onboarding a
customer (who does what, admin steps, the checklist): [docs/ONBOARDING.md](docs/ONBOARDING.md).

The steps below run the product straight from a clone of this repository (development,
the vendor's own demo environment).

Prerequisites: Terraform 1.10 or later, Python 3.10 or later (3.13 recommended), AWS CLI v2,
`make`, and administrator credentials for the customer account the first time.
[uv](https://docs.astral.sh/uv/) is used when installed.

1. **Fork** this repository into the customer's (or your) GitHub organization.
2. **Configure:**
   ```bash
   cp project.env.example project.env
   ```
   Edit `project.env`: at minimum `PROJECT_NAME`, `CUSTOMER_NAME`, `AWS_ACCOUNT_ID`,
   `AWS_REGION` and `DEPLOY_GITHUB_REPOSITORY`. Then check it:
   ```bash
   make config
   ```
3. **Bootstrap** (once per environment, with admin credentials; SSO and MFA profiles work):
   ```bash
   AWS_PROFILE=customer-admin make bootstrap
   ```
   Then connect GitHub Actions (needs `gh auth login` with admin rights on the fork):
   ```bash
   make github-setup
   ```
4. **Deploy** from your machine:
   ```bash
   make deploy
   ```
   or with GitHub Actions: merge a pull request to `main`, or run the deploy workflow by
   hand (see below).
5. **Prove it works:**
   ```bash
   make smoke-test
   ```
   This forces the test alarm into ALARM, checks that an investigation starts, fires it
   again to prove that duplicates are skipped, and resets the alarm. It runs one short
   investigation (a few US dollars).
6. **Open the operator web app** from the Agent Space in the AWS console
   (`terraform -chdir=terraform/main output agent_space_console_url`).

`make help` lists every target. `make test` runs all checks without AWS access.

## Configuration: project.env

`project.env.example` documents every setting. The rules:

- `project.env` is the single place you configure. It is gitignored: `make github-setup`
  uploads it as `PROJECT_ENV`, and the pipeline recreates the file from it. In a public
  repository that is a secret, because anyone can read its logs: the settings and every
  e-mail address and AWS account number in them are hidden there. In a
  private one it is a variable. Rerun `make github-setup` after editing it. (In a private fork you may commit it instead; remove it from `.gitignore`.
  The customer starter commits it.)
- It must not hold secrets; the validator refuses values that look like GitHub, AWS or
  Slack tokens and private keys.
- Unknown keys, wrong formats and missing required values are all reported at once.
- `scripts/config.py` is the only code that reads the file. It renders
  `build/backend.hcl` and `build/terraform.tfvars.json` (both gitignored) for Terraform.

The most important settings:

| Setting | Default | Notes |
| --- | --- | --- |
| `AWS_REGION` | `eu-north-1` | Stockholm. Also in Europe: Frankfurt, Ireland, London and Paris ([all Regions](https://docs.aws.amazon.com/devopsagent/latest/userguide/about-aws-devops-agent-supported-regions.html)). Only alarms of this Region are read. EU Agent Spaces keep inference in EU regions. |
| `OPERATOR_AUTH` | `iam` | Keep `iam`. `idc` (IAM Identity Center) is not ready: the deploy role has no rights for it yet, so AWS will probably refuse the deploy. |
| `DIRECTED_ACTIONS_ENABLED` | `false` | Keep off. On, an operator can approve changes the agent asks for, but the agent can still change nothing: this template gives it no role that may. |
| `AGENT_LOCALE` | service default | Language of answers, e.g. `sv-SE`. |
| `GITHUB_MODE` | `off` | `app` or `token`, see the next section. |
| `GITHUB_CODE_REVIEW` | `true` | App mode: the agent reviews every pull request of the connected repositories. New agents of the crew room start with the same. |
| `ALARM_NAME_PREFIXES` | `symptom-` | Crew room off: only alarms with these name prefixes start investigations. Crew room on: alarms of a project do under any name; these prefixes also send an alarm without a project to the main agent. |
| `DEDUP_WINDOW_MINUTES` | `60` | An alarm that goes off again within this time gets no second investigation, unless it was fixed. Crew room off: only while the first one is still open. |
| `ALERT_EMAILS` | empty | E-mail for costs and failures, and with the crew room on for everything a person has to act on. |
| `MAX_INVESTIGATIONS_PER_DAY` | `20` | Crew room on. An investigation of 8 minutes costs about USD 4, so 20 a day, every day, is about USD 2,400 a month. Longer ones cost more; chats and pull request reviews are extra. For a pilot, 5 a day is about USD 600 a month. |
| `MODEL_CHOICE_ENABLED` | `false` | Choose a named model for each agent. AWS bills it by the token, on top of AWS's agent; `MODEL_TOKENS_PER_DAY` limits a day. |
| `SERVICENOW_MODE` | `off` | `read` or `notes` ([ServiceNow, Preview](docs/ONBOARDING.md#servicenow-preview)). |
| `MONTHLY_INVESTIGATION_HOURS_ALERT` | `20` | About USD 600 at USD 30 per agent hour. |

## GitHub access

**How the agent gets access.** AWS Ops Agent does not use an AWS IAM role or OIDC to
read GitHub; GitHub does not accept AWS identities. GitHub trusts one of two things, and
the template supports both through `GITHUB_MODE`:

| Mode | How GitHub trusts the agent | Set up | Webhooks (deploy events, PR reviews) |
| --- | --- | --- | --- |
| `app` (recommended) | The AWS DevOps Agent GitHub App installed on the org, limited to selected repositories | Once per AWS account in the console: AWS Ops Agent > Capability providers > GitHub > Register. Choose **Read and write** when `GITHUB_CODE_REVIEW=true` (the agent comments on pull requests), otherwise **Read-only**. | Yes |
| `token` | A fine-grained personal access token stored by the service | Fully in Terraform. Export the token as `DEVOPS_AGENT_GITHUB_TOKEN` (CI: repository secret). | No |

In both modes Terraform connects **only the repositories listed in `GITHUB_REPOS`** to the
main Agent Space, so its agent sees nothing else, even if the app or token could. With the
crew room on, operators also choose repositories themselves: each crew agent is connected
to the one repository it is dragged onto, and nothing else.

Least-privilege GitHub permissions:

- **App:** choose *Only select repositories* during installation. *Read-only* is enough for
  investigations; pull request reviews (`GITHUB_CODE_REVIEW=true`, the default) need
  *Read and write*, because the agent posts its review as comments and a status check.
- **Fine-grained token:** resource owner = the organization, only the needed repositories,
  repository permissions *Contents: Read-only* and *Metadata: Read-only*, organization
  permission *Members: Read-only*. Set an expiry; rotating means changing the secret and
  redeploying (the template re-registers automatically when the token changes).

**Pull request reviews (code change risk analysis).** With `GITHUB_MODE=app` and
`GITHUB_CODE_REVIEW=true`, every **private** repository in `GITHUB_REPOS` gets an automatic
review each time a pull request is opened or updated: comments on the lines that carry a
risk, and the status check `aws-devops-agent/code-change-risk-analysis`, which fails only
when the agent recommends to block. AWS never reviews **public** repositories by itself; ask
the agent in chat there. To manage a repository:

1. Install the AWS DevOps Agent GitHub App on it (GitHub > Settings > Applications >
   AWS DevOps Agent > Configure > add the repository).
2. Add it to `GITHUB_REPOS` in `project.env` and rerun `make github-setup` (it uploads the
   file). The next deploy connects it: run the deploy workflow (*Actions*, *deploy*, *Run
   workflow*) or merge any pull request to `main`.
3. Optional, private repositories only: make the status check required in the repository's
   ruleset, so a change the agent wants to block cannot merge. A review that fails or takes
   too long passes the check and leaves a comment asking a person to look.

Setting `GITHUB_CODE_REVIEW=false` and redeploying switches the reviews off again.

Repository ids are looked up through the GitHub API at deploy time. For private
repositories without a token, write entries as `name:id`
(`gh api repos/OWNER/REPO --jq .id`).

## AWS roles and permissions

| Role | Trusted by | Permissions | Created by |
| --- | --- | --- | --- |
| `DevOpsAgentRole-AgentSpace-<prefix>` | `aidevops.amazonaws.com`, only this account's Agent Spaces | `AIDevOpsAgentAccessPolicy` (read only) + create the Resource Explorer service-linked role | main |
| `DevOpsAgentRole-WebappAdmin-<prefix>` | `aidevops.amazonaws.com` (AssumeRole, TagSession) | `AIDevOpsOperatorAppAccessPolicy` | main |
| `DevOpsAgentRole-SecondaryAccount-<suffix>` | Exactly this Agent Space ARN | `AIDevOpsAgentAccessPolicy` | module, per extra account |
| `DevOpsAgentRole-CrewAccount-<prefix>` | `aidevops.amazonaws.com`, only Agent Spaces of the main account | `AIDevOpsAgentAccessPolicy` + create the Resource Explorer service-linked role; explicit deny on secrets and stored data | the CloudFormation stack `<prefix>-crew-account` in each account connected in the crew room |
| `<prefix>-fn-alarm-trigger` | Lambda | Create, list and read investigations in the main Agent Space; with the crew room on, the crew table and calling the desk; its dead-letter queue | main |
| `<prefix>-fn-desk` | Lambda | Create and list investigations in the main Agent Space and in those tagged `devops-agent-crew=<prefix>`; read alarms and tags; the crew table; publish to the alert e-mail and Slack topics; read the Teams links and, unless `SERVICENOW_MODE=off`, the ServiceNow sign-in, and the Jira sign-in in Secrets Manager | main, `CREW_ENABLED` |
| `<prefix>-fn-usage-guard` | Lambda | `aidevops:GetAccountUsage`, `cloudwatch:PutMetricData` in its namespace | main |
| `<prefix>-fn-crew` | Lambda | Create Agent Spaces only with the crew tag, and change, chat with or delete only tagged ones; never the main Agent Space (explicit deny); pass the two agent roles to the service; add tool servers (MCP) with the crew tag and remove only those; its DynamoDB table; read alarms and tags; Slack topics and channel configurations; the secrets it makes itself (`<prefix>-crew-*`); call the desk; hand alarms of connected accounts to the alarm trigger and the fixer; with code fixes on, read the `<prefix>-github-fixer` secret; with `ASSISTANT_ENABLED`, call its two Claude models, use the bucket for files sent to Help, and with a voice Region Transcribe and Polly there | main, `CREW_ENABLED` |
| `<prefix>-fn-slack` | Amazon Q Developer in chat | None: it only posts notifications | main, `CREW_ENABLED` |
| `<prefix>-fn-disk-remediation` | Lambda | Describe instances and volumes; snapshot and grow only volumes tagged `devops-agent-disk-auto-grow=true`; run only the project's two SSM documents; publish to the owners topic; with the crew room on, read the tags of alarms and of what they watch, the crew table and calling the desk | main, `DISK_REMEDIATION_ENABLED` |
| `<prefix>-fn-fixer` | Lambda | Read findings of and chat with crew agents, read findings in the main Agent Space; the crew table; call the desk; describe alarms; with code fixes on, read the `<prefix>-github-fixer` secret | main, `CREW_ENABLED` |
| `<prefix>-fn-model` | Lambda | List and call models on Amazon Bedrock, without worldwide routes unless `MODELS_ALLOW_GLOBAL`; use the reader role below; the crew table; call the desk and the code reader. No secrets | main, `MODEL_CHOICE_ENABLED` |
| `<prefix>-fn-code-reader` | Lambda | Read the `<prefix>-github-fixer` secret and single items of the crew table. No model runs in it | main, `MODEL_CHOICE_ENABLED` and `CODE_FIXES_ENABLED` |
| `DevOpsAgentRole-Reader-<prefix>` | Only `<prefix>-fn-model` | Read alarms, metrics, logs, CloudTrail events and the settings of some resources | main, `MODEL_CHOICE_ENABLED` |
| `<prefix>-github-deploy` | GitHub OIDC, only jobs in the GitHub environment `ENVIRONMENT` of your fork (limited to `DEPLOY_GITHUB_BRANCH`) | Scoped deploy permissions, see below | bootstrap |
| `<prefix>-github-plan` | GitHub OIDC, only pull requests of your fork | Read-only refresh of the stack's own resources, and settings (never conversations or findings) of the account's agents, CloudFront addresses, log groups and alarms; state lock | bootstrap |

**Guard rails against privilege escalation.** Code pushed to the deploy branch runs with
the deploy role, so the role is built so that it cannot hand out more than the stack needs:

- It can create roles only with a **permissions boundary**: `<prefix>-fn-*` roles must carry
  `<prefix>-lambda-boundary` (only the AWS actions the stack's functions use), and
  `DevOpsAgentRole-*-<prefix>` roles must carry `<prefix>-agent-boundary` (no IAM writes,
  Organizations, account, SSO or AssumeRole; no secrets or stored data such as S3 objects
  and table rows; no commands on servers and no changes to the main services).
- It can attach only `AIDevOpsAgentAccessPolicy` and `AIDevOpsOperatorAppAccessPolicy`, can
  pass agent roles only to the DevOps Agent service and Lambda roles only to Lambda.
- It can give Kubernetes read access to the agent role only. Commands on servers and new
  CloudFront addresses are possible only with `DISK_REMEDIATION_ENABLED` and
  `CREW_CDN_ENABLED`. With CloudFront on, someone who takes over a deploy could also reach
  the account's other CloudFront distributions.
- An explicit deny stops it from changing the CI roles, the boundaries or removing a boundary.
- In `GITHUB_MODE=token` the plan role is denied the state file (it contains the token), and
  pull request plans are skipped.

## GitHub Actions (OIDC, no stored AWS keys)

1. Run `make bootstrap`, then `make github-setup`. The second one creates the **GitHub
   environment** named like `ENVIRONMENT`, allows deployments from `DEPLOY_GITHUB_BRANCH`
   only, and sets the repository variables `AWS_DEPLOY_ROLE_ARN` and `AWS_PLAN_ROLE_ARN`.
   Without `gh`, do the same by hand in Settings > Environments and Settings > Secrets and
   variables > Actions (`make bootstrap` then needs
   [a setting](docs/ONBOARDING.md#bootstrap-without-github-access)). The branch restriction
   is required: the AWS role trusts the environment.
2. Optional: a manual approval before each deploy. Raise the required approvals in the
   `production-branch` ruleset (running `make github-setup` again keeps your number).
   Required reviewers on the environment do the same, but on a private repository they
   need GitHub Enterprise.
3. Token mode only: add the environment secret `DEVOPS_AGENT_GITHUB_TOKEN`.
4. Branch model: `main` is production. Work on feature branches and open pull requests;
   `make github-setup` adds a ruleset so `main` only changes through pull requests with
   passing tests. Pull requests run tests and a read-only `terraform plan`;
   pushes to `DEPLOY_GITHUB_BRANCH` run tests and deploy infrastructure and application
   (the Lambda code is built in the pipeline and published by Terraform when it changes).
5. Optional: set the repository variable `RUN_SMOKE_TEST=true` to run `make smoke-test`
   after every deploy (`RUN_SMOKE_TEST=true make github-setup` sets it).

If the account already has a GitHub OIDC provider, set `CREATE_GITHUB_OIDC_PROVIDER=false`.

## Kubernetes and other accounts

**EKS.** List clusters in `EKS_CLUSTER_NAMES`. Each gets an access entry for the agent's
role with `AmazonEKSViewPolicy` (workloads, events and pods, no Secrets) and the
Kubernetes group `devops-agent-readers`. The clusters must use access entries
(authentication mode `API` or `API_AND_CONFIG_MAP`). To let the agent read GitOps
objects as well, such as Argo CD applications, bind a read-only ClusterRole to that group
in the cluster:

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata:
  name: devops-agent-gitops-reader
rules:
  - apiGroups: ["argoproj.io"]
    resources: ["applications", "applicationsets", "appprojects", "workflows", "rollouts"]
    verbs: ["get", "list", "watch"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: devops-agent-gitops-reader
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: devops-agent-gitops-reader
subjects:
  - apiGroup: rbac.authorization.k8s.io
    kind: Group
    name: devops-agent-readers
```

**Other AWS accounts.** In each extra account, apply `terraform/modules/secondary-account-role`
with that account's credentials, passing the main stack's output `agent_space_arn`. It
creates a read-only role that trusts only this Agent Space. Add its output `role_arn` to
`SOURCE_ACCOUNT_ROLE_ARNS` in `project.env` and deploy; the Agent Space is then associated
with that account. This is for the main agent. The agents of the crew room, and the alarms of
other accounts, are connected in the app without Terraform
([More AWS accounts](docs/ONBOARDING.md#connecting-more-aws-accounts-preview)).

## Releases and the customer starter

Customers deploy a **release**, not this repository. Pushing a tag `vX.Y.Z` on `main` runs
`.github/workflows/release.yml`: `make test`, the Lambda build, then a GitHub Release with

| Asset | Contents |
| --- | --- |
| `devops-agent-vX.Y.Z.tar.gz` | Terraform, scripts, skills, `Makefile`, the prebuilt `lambda.zip` and `release.json` |
| `devops-agent-vX.Y.Z.tar.gz.sha256` | Its checksum |
| `devops-agent-starter-vX.Y.Z.tar.gz` | The customer starter ([`starter/`](starter)), its `VERSION` pinned to this release and the bundle's sha256 |
| `release.json` | Version and the bootstrap digest (fingerprint of `terraform/bootstrap`, `scripts/bootstrap.sh`, `scripts/lib.sh` and the bootstrap inputs `scripts/config.py` renders from the example settings, in every GitHub mode and with an existing OIDC provider) |

Archives are reproducible. `scripts/build_lambda.sh` unpacks `lambda.zip` when it runs
inside a release, so customers deploy exactly the code that was tested. Run the workflow by
hand (*Run workflow*) for a dry run: same files, kept as a workflow artifact, nothing published.

The release waits for the desktop apps, so that it has all of them or is not published. Building them
takes about half an hour and needs a Mac at GitHub, and sometimes none is free (*The job was not
acquired by Runner*). Nothing is published then and nothing is broken: open the run of the tag and
press **Re-run failed jobs**. Don't make a new tag.

The starter repository holds `project.env` (committed: it is private and the file holds no
secrets), `VERSION` (`repository`, `version`, `sha256`) and three workflows: `ci.yml`
(verify the release, validate, plan), `deploy.yml` (deploy the pinned release on merge to
`main`) and `upgrade.yml`. Every `make` target in the starter downloads the pinned release
into `.release/`, checks its sha256 and runs the same target there with the customer's
`project.env`.

`upgrade.yml` runs on weekday mornings and opens a pull request that bumps `VERSION` and
updates the starter files that changed (`Makefile`, `scripts/release.py`, the workflows),
with the release notes. Patch releases are labelled `auto-merge` and merge themselves when
the required `Verify release` check passes, which needs a successful plan. They wait for
a person when nothing can be planned (`GITHUB_MODE=token`), when that check is not required on
`main`, or without `UPGRADE_PR_TOKEN`. Minor and major releases, and upgrades that
would replace a starter file edited in the customer repository, wait for review. When the
bootstrap digest differs between the pinned and the new release, the pull request is
labelled `needs-bootstrap`, says at the top that the AWS administrator must run
`make bootstrap` first, never auto-merges, and its check fails until the label is removed.
Release notes of such releases say so too. Details: [docs/ONBOARDING.md](docs/ONBOARDING.md#upgrades).

## Full disks: fixed or escalated

With `DISK_REMEDIATION_ENABLED=true`, a disk alarm is handled end to end. Create the
alarm on the CloudWatch agent metric `disk_used_percent` (dimensions `InstanceId` and
`path`, for example threshold 90) and name it with one of `ALARM_NAME_PREFIXES`.

| The disk | What happens |
| --- | --- |
| EBS volume tagged `devops-agent-disk-auto-grow=true` | Snapshot first (point-in-time copy), then the volume grows in place by `DISK_GROW_PERCENT` (EBS Elastic Volumes: no data is moved, the server keeps running), then the partition and file system grow. The owner gets what was done, before and after. |
| Not tagged (the value must be exactly `true`), at its cap (`DISK_MAX_GIB` or tag `devops-agent-disk-max-gib`), last size change not finished yet, not on the last partition, no `growpart` on the server, LVM, RAID, encrypted, not EBS, not ext4/XFS, Windows, a metric-math alarm | Nothing is changed (checked before the snapshot). The owner gets a summary: how full, the largest folders, why it was not grown and what to do. |
| The disk is not full: it is well below the alarm's limit by now, nothing is mounted at the path, or the server sends no data | Nothing is changed. The owner is told what to check. |
| Four size changes in 24 hours (AWS's limit) | AWS refuses the change after the snapshot was taken. The owner is told. |
| Volume already bigger than its file system (an earlier last step failed) | No new snapshot or resize: only the partition and file system grow. |
| Resized, but the partition or file system could not grow | The owner is told the new volume size, the snapshot, and the two commands to finish by hand. |

In both cases the alarm also starts an investigation, which looks for
what filled the disk (skill `disk-space`). With the crew room on, both are one case, which also
shows when nothing is investigated (paused, or the daily limit is reached). A disk that fills up
again and cannot be made bigger is told again. A paused agent or a project set to **Look and
tell only** stops the disk fix too. Nothing is ever deleted or shrunk. Two alarms
on one disk (for example at 80 % and 90 %): the second waits for the first and stays quiet
if that fixed it.

**After an automatic resize, update the disk size in Terraform** (`size` on the
`aws_ebs_volume`, or `volume_size` in the server's block device), or the next deploy tries
to shrink the disk, which AWS refuses, and fails. The message says which value.

- **Who is told:** `FIRST_CONTACT_EMAILS` (required) get every message, including
  servers without an owner tag. `OWNER_CONTACTS`
  (`owner=email`) get messages about servers or volumes tagged
  `devops-agent-owner=<owner>`. Each address confirms an SNS subscription e-mail once.
  If a run itself fails, the owners get only the plain message; the failure details go
  to `ALERT_EMAILS`.
- **Needs on the servers:** the SSM agent online (Linux), and `growpart`
  for partitioned disks (package `cloud-utils-growpart` on Amazon Linux and Red Hat,
  `cloud-guest-utils` on Ubuntu and Debian; checked before anything is resized); ext4 and XFS are supported.
- **Guardrails:** volumes can only be resized and snapshotted when they carry the
  tag (enforced by IAM, not only by the code); the function can run only the
  project's two SSM documents (one read-only, one that only grows file systems); it
  is never retried, so a volume is resized at most once per alarm.
- Snapshots are tagged `devops-agent-remediation` and kept; delete them when no
  longer needed.
- An environment bootstrapped before this feature needs the bootstrap run again by
  its AWS administrator first ([onboarding](docs/ONBOARDING.md#when-the-admin-must-run-the-bootstrap-again)).

## Crew room (web app)

An optional app in the same AWS account, turned on with `CREW_ENABLED=true` and
`CREW_ADMIN_EMAILS`. The deploy output `crew_url` is its address. With `CREW_CDN_ENABLED=true`
that is a CloudFront address (nothing cached); `crew_function_url` is always the direct Lambda
address. Its design is described in [docs/design](docs/design/README.md).

| Page | What people do there |
| --- | --- |
| **Agents** | Add projects and agents, put an agent on a project, choose its playbooks, start it, chat with it. Choose each project's channels and what the agent may do there |
| **Cases** | See every alarm and ticket: *Working on it*, *Waiting for you*, *Fixed* or *Closed*. Take one, close it, or have it investigated again |
| **Alarms** | **Check my alarms**, and say whose an alarm is |
| **Setup** | Go from nothing to a tested agent in seven steps, see what is connected, add more, pause the agent |
| **History** | See who changed what |

- **One agent per project, one project per agent.** Each agent is its own Agent Space, with the
  tag `devops-agent-crew=<prefix>`, connected to that one repository. Removing the agent deletes
  its Agent Space.
- **Playbooks** are what an agent knows: the built-in ones in `knowledge/skills` and the team's
  own, written in the app. Each says how far it goes: *looks only*, *suggests changes* or *fixes
  automatically* (only full disks). No playbook lets an agent run commands on servers.
- **A model for each agent**, optional (`MODEL_CHOICE_ENABLED`). An agent is on *AWS chooses* until somebody
  picks a named model on Amazon Bedrock. That model then chats and writes fixes, and can only read. A person merges its
  fixes, and AWS's agent still investigates
  ([how](docs/START-HERE.md#126-choose-a-model-for-an-agent)).
- **Failed GitHub Actions runs** go to the agent of their project
  ([setup](docs/ONBOARDING.md#github-actions-failures)). GitHub sends them, signed, to the app's
  public `POST /hooks/github`. Runs from forks are ignored. They count for the daily limit.
- **Other tools** ([setup](docs/ONBOARDING.md#other-tools)): agents can read docs, monitoring and more
  through MCP servers that take a key. Only tools that the server marks as reading are used, and the
  fixes of such an agent always wait for a person.
- **Private repositories** are listed by name with code fixes on; otherwise they are added by
  name and number (`gh api repos/OWNER/REPO --jq .id`).
- **Sign-in:** a Cognito user pool with invited people only, their own password and a code from an
  authenticator app. The address is public, but every API call needs a valid token.
- **Storage:** one DynamoDB table, with point-in-time recovery
  ([what is kept, and how long](docs/ONBOARDING.md#data-what-is-sent-where-and-how-long-it-is-kept)).
- **As an app:** *Get the app* offers the desktop app and installing from the browser. The app
  only shows your crew room, so a new version of the product needs no new app. Where the
  downloads come from: [docs/ONBOARDING.md](docs/ONBOARDING.md#get-the-app).
- **Try it without AWS:** `make crew-dev` runs the app on http://localhost:8787 against a
  simulated AWS, Slack, Teams, ServiceNow, Jira and tool servers. `CREW_DEV_MODELS=1 make crew-dev` adds the choice of a model.

### Whose alarm is it?

With the crew room on, every CloudWatch alarm of this account and Region (and of the accounts connected
in the crew room, over the public `POST /hooks/alarms`) that goes off is
checked, whatever its name. The first of these that gives an answer decides:

1. What a person chose on the **Alarms** page.
2. The tag `devops-agent-repo=<repository name>` on the alarm. (`devops-agent-ignore=true` there
   means: leave it alone, also when its disk is full.)
3. The same tag on what the alarm watches, and after that on its cluster or load balancer.
4. For a composite alarm, the same steps for the alarms it combines.

It can tell what an alarm watches for: EC2 instances, volumes, Auto Scaling groups, NAT and
transit gateways and VPN connections; load balancers and target groups; Lambda functions and
Lambda log groups; ECS services, ECS and EKS clusters; RDS and Aurora, DynamoDB, ElastiCache,
Redshift and OpenSearch; EFS and FSx; SQS, SNS, S3, Kinesis, Firehose and EventBridge rules on
the default bus; Step Functions, HTTP and WebSocket APIs, AppSync, Cognito user pools and
certificates. For anything else, such as a REST API in API Gateway, tag the alarm itself.

Tag everything a repository deploys, in its Terraform:

```hcl
provider "aws" {
  default_tags { tags = { "devops-agent-repo" = "orders-service" } }
}
```

Terraform does not put `default_tags` on `aws_autoscaling_group`: add a `tag` block there with
`propagate_at_launch = true`, or tag the alarm.

An alarm without a project is not lost: a person is told, and with a name from
`ALARM_NAME_PREFIXES` the main agent also investigates it. Alarms that AWS makes for scaling and
this stack's own alarms get no case.

## Knowledge as code

- `knowledge/AGENTS.md`: standing instructions for every task (ground rules, escalation,
  answer format, platform facts). Fill in the platform section per customer.
- `knowledge/skills/<name>/SKILL.md`: one skill (playbook) per folder. The folder name is
  the skill name (a-z, 0-9 and -, not starting with `team-`); `description:` in the
  frontmatter tells the agent when to use it. The crew room also reads `title`,
  `summary`, `group` (Investigate, Servers and containers, Data and queues, Delivery,
  Cost and capacity, Security, Code), `acts` (`looks` or `suggests`; `fixes` only with
  an automation behind it) and `recommended: true`. Add a folder and redeploy to add a
  playbook for every agent; `make test` checks the frontmatter.
- `knowledge/agents/weekly-report/AGENT.md`: the weekly operations report custom agent
  (`WEEKLY_REPORT_ENABLED=true`).

## Alarms that start investigations

Good alarms show user impact (ALB 5xx, no healthy targets, application errors, pods not ready)
and do not flap: several periods in a row, and one alarm per problem. An alarm that goes off
again is added to its open case and gets no second investigation. `DEDUP_WINDOW_MINUTES` does
the same for a case that has just ended, unless it was fixed.

Without the crew room, only alarms with a name from `ALARM_NAME_PREFIXES` count, for example
`symptom-orders-5xx`, and a new investigation is skipped while one for the same alarm is open.
Close investigations when the incident is solved, so that a new incident gets its own.

## Operations

| Activity | Frequency |
| --- | --- |
| Review investigations and duplicates | Weekly in the pilot, then monthly |
| Agent hours against budget (`<prefix>-investigation-hours` alarm) | Automatic, e-mail via `ALERT_EMAILS` |
| Agent hours this month: investigations, evaluations and chats together, without pull request reviews (`<prefix>-agent-hours` alarm, `MONTHLY_AGENT_HOURS_ALERT`, 40 by default) | Automatic, e-mail via `ALERT_EMAILS` |
| Any usage type at 80 % of the account's monthly limit; past 100 % the agent stops until next month or a raised quota (`<prefix>-usage-limit` alarm) | Automatic, e-mail via `ALERT_EMAILS` |
| Dead-letter queue (`<prefix>-automation-failures` alarm). To replay an alarm: read the message in the queue, fix the cause, and invoke the function again with the original event | Automatic |
| The project of an alarm could not be looked up, so the main Agent Space got it (`<prefix>-routing-failures` alarm, crew room on) | Automatic, e-mail via `ALERT_EMAILS` |
| A message could not be sent, or ServiceNow could not be read for 15 minutes (`<prefix>-desk-errors`); the desk has not run for 30 minutes (`<prefix>-desk-silent`); an alert e-mail failed (`<prefix>-alerts-not-sent`). Crew room on | Automatic, e-mail via `ALERT_EMAILS` |
| The end of an investigation or an open case could not be handled (`<prefix>-fixer-errors` alarm, crew room on). These failures do not go to the dead-letter queue | Automatic, e-mail via `ALERT_EMAILS` |
| Tune noisy or flapping alarms | Monthly |
| Review IAM roles and EKS access | Quarterly |
| Update AGENTS.md and skills | On change, through pull requests |

Cost: about USD 0.0083 per second of active agent work (about USD 30 per agent hour), no
fixed fee. The serverless parts cost cents per month. **Pull request reviews are free until
1 February 2027 and billed after that**; AWS does not report them in the usage these alarms
read, so set an AWS Budgets alert too, or turn them off: `GITHUB_CODE_REVIEW=false` for the main
agent and new agents of the crew room, and *Check every change* on the Setup tab of each agent that exists.

## Remove

```bash
make destroy
```

This deletes the Agent Space with its investigations, plus everything else in the main
stack, and first what the crew room made itself: its agents' Agent Spaces, its secrets
(webhooks, Teams links, the ServiceNow and Jira sign-ins), the tool servers it connected, its Slack topics and its Amazon Q channel configurations. Anything whose tags it cannot read is
listed before the confirmation and left in place, for the operator to remove by hand.
The bootstrap stack (state bucket, boundaries, CI roles) stays. Its state is in the
bucket under `bootstrap/<prefix>.tfstate`. An account-level GitHub App registration
is removed in the console.

To remove the bootstrap stack too, when no environment of the project is left: Terraform
refuses to delete the state bucket and GitHub's OIDC provider, which other repositories may use,
so take both out of the state first. As the AWS
administrator, right after a `make bootstrap` on the same computer (it prepares the folder
and the variables; in a customer repository, start in `.release`):

```bash
cd terraform/bootstrap
eval "$(aws configure export-credentials --profile customer-admin --format env)"
terraform state rm $(terraform state list | grep -E '^aws_(s3_bucket|iam_openid)')
terraform destroy -var-file=../../build/bootstrap.tfvars.json
```

Then empty and delete the bucket by hand in the S3 console. If no other repository signs in to
this account from GitHub, delete the provider in the IAM console too.

## Repository layout

```
project.env.example        all settings, documented
Makefile                   entry point (make help); dev.mk adds test and crew-dev
scripts/config.py          validates project.env, renders Terraform inputs
scripts/*.sh               build, bootstrap, deploy, destroy, github-setup
scripts/smoke_test.py      end-to-end test against a deployed stack
scripts/crew_dev.py        the crew room on localhost against a simulated AWS
scripts/crew_models.py     the simulated models of Amazon Bedrock for it
scripts/package_release.py release bundle, checksum and starter archive
src/devops_agent_lambdas/  alarm_trigger, desk, fixer, disk_remediation, usage_guard (one
                           module each); crew/ (the crew room app and its web/ files); shared
                           modules: cases (every case and its messages), projects, alarms,
                           notify, slack, teams, servicenow, jira, github_app and others
terraform/bootstrap/       state bucket, boundaries, GitHub OIDC roles
terraform/main/            the agent stack (+ tests/ with mocked providers)
terraform/modules/         secondary-account-role
knowledge/                 AGENTS.md, skills, custom agents
starter/                   the customer repository: VERSION, Makefile, workflows
tests/                     pytest (API calls validated against the real API model,
                           scripts run against stub CLIs)
docs/                      START-HERE.md, ONBOARDING.md; design/ (the crew room's design system)
.github/workflows/         ci.yml (test + plan), deploy.yml (deploy via OIDC),
                           release.yml (tag vX.Y.Z -> GitHub Release)
```

## Limits and open points

- One Region. Alarms of other AWS accounts are picked up when those accounts are connected in the
  crew room; `SOURCE_ACCOUNT_ROLE_ARNS` alone only lets the main agent read them. Tags are not looked up in other
  accounts, and the full-disk fix works in the main account only.
- ServiceNow, Jira, Microsoft Teams, other tools and more AWS accounts are in Preview.
- Jira: one Jira Cloud site, at most 20 new tickets a day for each project. Jira tickets do not start cases.
- Named models are not tested by us for finding causes, so they do not investigate. Their real
  use and cost are not measured yet.
- The daily limit counts investigations, not minutes or money. Set an AWS Budgets alert too.
- GitHub App registration (`GITHUB_MODE=app`) is a one-time browser step per AWS account;
  AWS does not offer it through an API. Token mode is fully automated.
- The operator web app is public HTTPS; private access is not documented by AWS.
  Operators open it through the AWS console, so ask for MFA there.
- What looks like a password or key is taken out of messages, but personal data is not. Mask it
  in application logs.
- Private EKS API endpoints: verify that the agent can reach them, or add a private connection.
