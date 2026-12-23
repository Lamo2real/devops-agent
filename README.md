# AWS DevOps Agent: serverless template for Swedish B2B customers

A forkable template that sets up [AWS DevOps Agent](https://docs.aws.amazon.com/devopsagent/latest/userguide/about-aws-devops-agent.html)
(renamed AWS Ops Agent in December 2026; the AWS console shows the new name)
in a customer's own AWS account. You configure one file (`project.env`) and deploy with
one command or from GitHub Actions through OIDC. There are no servers: only managed AWS services,
small Python Lambda functions and Terraform.

**Setting it up for a customer?** Follow [docs/START-HERE.md](docs/START-HERE.md): every
step in order, with what you should see and what to do if you don't.

It follows the pilot design: **investigate first** (read only), symptom alarms start
investigations, code fixes go through Git, and data and inference stay in the EU.

```
CloudWatch symptom alarm ──► EventBridge rule ──► Lambda alarm-trigger ──► AWS DevOps Agent
  (name starts with "symptom-")    (state = ALARM)      (dedup + idempotent)     investigation
                                                                                     │
       GitHub repos (App or token) ◄── reads code, commits, deployments ───────────┤
       EKS (view only), CloudWatch, CloudTrail, other accounts ◄── reads ──────────┘
                                                                                     ▼
                          Operators read the root cause in the web app; fixes become GitHub issues,
                          or pull requests with code fixes on (crew room, below)

EventBridge (hourly) ──► Lambda usage-guard ──► CloudWatch metrics ──► alarm ──► SNS e-mail
Failures ──► SQS dead-letter queue ──► alarm ──► SNS e-mail

Optional:
Disk alarm ──► Lambda disk-remediation ──► snapshot, grow the volume, or tell the owner
Investigation done ──► Lambda fixer ──► pull request with the fix ──► owner in Slack
Operators ──► Lambda crew (function URL, CloudFront optional) ──► crew agents (one Agent Space each)
```

## What gets created

| Stack | Resources | Purpose |
| --- | --- | --- |
| `terraform/bootstrap` (once per environment) | S3 state bucket (shared per project), GitHub OIDC provider (or reuse), two permissions boundaries, `<prefix>-github-deploy` and `<prefix>-github-plan` roles | Terraform state, guard rails and keyless CI deploys |
| `terraform/main` | Agent Space, monitoring account association, `DevOpsAgentRole-AgentSpace-*` (read only), `DevOpsAgentRole-WebappAdmin-*` (operator web app) | The agent itself |
| | GitHub registration (token mode) and one association per repository | Code access, only the listed repositories |
| | EventBridge rule, `alarm-trigger` Lambda, SQS DLQ | Alarms start investigations |
| | `usage-guard` Lambda, CloudWatch alarms, SNS topic | Cost and failure alerts |
| | AGENTS.md, skills, weekly report agent + trigger | Knowledge managed as code |
| | EKS access entries, extra account associations (optional) | Kubernetes and multi-account read access ([below](#kubernetes-and-other-accounts)) |
| | `crew` Lambda with a function URL, DynamoDB table, Cognito user pool, CloudFront distribution (optional) | Crew room (`CREW_ENABLED`, `CREW_CDN_ENABLED`) |
| | `<prefix>-fn-slack` role for Amazon Q Developer in chat; the app creates one SNS topic and channel configuration per owner channel | Owner messages in Slack (`SLACK_TEAM_ID`) |
| | `disk-remediation` Lambda, two SSM documents, owners SNS topic, EventBridge rule | Full-disk fix (`DISK_REMEDIATION_ENABLED`) |
| | `fixer` Lambda, Secrets Manager secret `<prefix>-github-fixer`, EventBridge rules | Code fixes as pull requests (`CODE_FIXES_ENABLED`) |
| `terraform/modules/secondary-account-role` | Read-only role in another account | Multi-account monitoring |

## Quick start

**Licensed customers do not fork this repository.** They run a thin starter repository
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
  e-mail address in them are hidden there (the account id still shows in role names). In a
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
| `AWS_REGION` | `eu-north-1` | Stockholm. Frankfurt or Ireland as alternatives. EU Agent Spaces keep inference in EU regions. |
| `OPERATOR_AUTH` | `iam` | `idc` for IAM Identity Center (Entra ID or Okta with MFA), recommended for production. |
| `DIRECTED_ACTIONS_ENABLED` | `false` | Keep off in the pilot. When on, each change still needs operator approval. |
| `AGENT_LOCALE` | service default | Language of answers, e.g. `sv-SE`. |
| `GITHUB_MODE` | `off` | `app` or `token`, see the next section. |
| `GITHUB_CODE_REVIEW` | `true` | App mode: the agent reviews every pull request of the connected repositories. |
| `ALARM_NAME_PREFIXES` | `symptom-` | Only alarms with these name prefixes start investigations. |
| `DEDUP_WINDOW_MINUTES` | `60` | Flapping protection per alarm. |
| `MONTHLY_INVESTIGATION_HOURS_ALERT` | `20` | About USD 600 at USD 30 per agent hour. |

## GitHub access

**How the agent gets access.** AWS DevOps Agent does not use an AWS IAM role or OIDC to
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
| `<prefix>-fn-alarm-trigger` | Lambda | Create, list and read investigations in this Agent Space and, with the crew room on, in Agent Spaces tagged `devops-agent-crew=<prefix>`; read alarm and resource tags; read the crew table (and record incidents and alarm state with code fixes on); publish to the owner channels; its dead-letter queue | main |
| `<prefix>-fn-usage-guard` | Lambda | `aidevops:GetAccountUsage`, `cloudwatch:PutMetricData` in its namespace | main |
| `<prefix>-fn-crew` | Lambda | Create Agent Spaces only with the crew tag, and change, chat with or delete only tagged ones; never the main Agent Space (explicit deny); pass the two agent roles to the service; its DynamoDB table; Slack topics and channel configurations; with code fixes on, read the `<prefix>-github-fixer` secret | main, `CREW_ENABLED` |
| `<prefix>-fn-slack` | Amazon Q Developer in chat | None: it only posts notifications | main, `SLACK_TEAM_ID` |
| `<prefix>-fn-disk-remediation` | Lambda | Describe instances and volumes; snapshot and grow only volumes tagged `devops-agent-disk-auto-grow=true`; run only the project's two SSM documents; publish to the owners topic and owner channels; with code fixes on, note the disk's real size in the crew table | main, `DISK_REMEDIATION_ENABLED` |
| `<prefix>-fn-fixer` | Lambda | Read findings of and chat with crew agents only; the crew table; read the `<prefix>-github-fixer` secret; describe alarms; publish to the owner channels | main, `CODE_FIXES_ENABLED` |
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
with that account.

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

The starter repository holds `project.env` (committed: it is private and the file holds no
secrets), `VERSION` (`repository`, `version`, `sha256`) and three workflows: `ci.yml`
(verify the release, validate, plan), `deploy.yml` (deploy the pinned release on merge to
`main`) and `upgrade.yml`. Every `make` target in the starter downloads the pinned release
into `.release/`, checks its sha256 and runs the same target there with the customer's
`project.env`.

`upgrade.yml` runs on weekday mornings and opens a pull request that bumps `VERSION` and
updates the starter files that changed (`Makefile`, `scripts/release.py`, the workflows),
with the release notes. Patch releases are labelled `auto-merge` and merge themselves when
the required `Verify release` check passes; minor and major releases, and upgrades that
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
| Four size changes in 24 hours (AWS's limit) | AWS refuses the change after the snapshot was taken. The owner is told. |
| Volume already bigger than its file system (an earlier last step failed) | No new snapshot or resize: only the partition and file system grow. |
| Resized, but the partition or file system could not grow | The owner is told the new volume size, the snapshot, and the two commands to finish by hand. |

In both cases the alarm also starts an AWS DevOps Agent investigation, which looks for
what filled the disk (skill `disk-space`). Nothing is ever deleted or shrunk. Two alarms
on one disk (for example at 80 % and 90 %): the second waits for the first and stays quiet
if that fixed it.

**After an automatic resize, update the disk size in Terraform** (`size` on the
`aws_ebs_volume`, or `volume_size` in the server's block device), or the next deploy tries
to shrink the disk, which AWS refuses, and fails. The message says which value: e-mails
give it in GiB, Slack in GB.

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

An optional app, hosted in the same AWS account, where people manage a team of agents
in plain words: add an agent, choose what it can do, drag it onto a project (on a
touch screen: tap it, then *Send here*), press
Start, and chat with it. (In AWS terms each agent is its own Agent Space, a project is a GitHub
repository, "what it can do" is a set of playbooks (skills), and Start is a deploy.) Turn it on with
`CREW_ENABLED=true` and list the people in `CREW_ADMIN_EMAILS`; the deploy output
`crew_url` is the address. With `CREW_CDN_ENABLED=true` the app gets a CloudFront
address (`https://<id>.cloudfront.net`, nothing cached, every request goes to the app)
and `crew_url` shows that one; `crew_function_url` is always the direct Lambda URL. The look is a warm light theme with plain language;
the design system is described in [docs/design](docs/design/README.md).

| Person does | What happens in AWS |
| --- | --- |
| **Add an agent** | A draft on the board (no AWS resources yet); it shows at once and is removed again if the server refuses |
| Drag it onto a project, choose what it can do, **Start** | A new Agent Space for this agent (tag `devops-agent-crew=<prefix>`), the monitoring account, its special instructions as AGENTS.md, one skill asset per playbook, one GitHub association for its repository with pull request review on or off, and a webhook for failed GitHub Actions runs (its secret in Secrets Manager) |
| Change what it can do, **Save changes** | Only the difference is applied (playbooks added, removed or changed since, repository joined or left, review switched) |
| **Add your own playbook** | A team playbook on the board; agents get it when it is picked and saved |
| **Chat** | A chat with that agent (AWS DevOps Agent chat API); the answer streams into the app |
| **Remove** (after a confirmation) | The agent's Agent Space is deleted, then its webhook secret |

- **One agent per Agent Space, one agent per repository.** Each agent works on exactly
  one repository and each repository takes exactly one agent. Dropping an agent on
  another repository moves it; a repository that already has an agent refuses a
  second one (in the app and in the API). Several agents can work at once, each on
  its own repository with its own skills and orders.
- **Alarms go to the agent of their project.** With the crew room on, every CloudWatch
  alarm is checked, of any kind (CPU, memory, disk, errors, queue depth...). It belongs
  to a project when the alarm, or what it watches, has the tag
  `devops-agent-repo=<repository name>`. The one agent on that repository then
  investigates it in its own Agent Space. Any other alarm (outside every project, or on
  a repository without a deployed agent) goes to the main Agent Space when its name
  matches `ALARM_NAME_PREFIXES`, and is ignored otherwise. An alarm with such a name
  also goes there when its project cannot be looked up, or the project's agent space
  refuses it, so it is never lost. What it watches is found from
  the metric's dimensions: server (`InstanceId`), Auto Scaling group, volume, database
  and Aurora cluster, function, table, queue, topic, bucket, ElastiCache cluster, state
  machine, HTTP or WebSocket API (`ApiId`), Kinesis stream (`StreamName`), OpenSearch
  domain (`DomainName` with `ClientId`), load balancer and target group, ECS service and
  ECS or EKS cluster. For anything else, for example a REST API in API Gateway (its
  metrics name the API but do not identify it), tag the alarm itself
  `devops-agent-repo`. Tag everything a repository deploys, in its Terraform:

  ```hcl
  provider "aws" {
    default_tags { tags = { "devops-agent-repo" = "orders-service" } }
  }
  ```
- **Problems end in a fix, as a pull request** (`CODE_FIXES_ENABLED=true`). When the
  agent knows the cause of its repository's alarm, it is asked for the smallest change
  that fixes it (a bigger disk, more memory, a longer timeout...). Only a raised value
  of an existing Terraform setting is accepted; that change is opened as a pull request on a `devops-agent/fix-*` branch:
  never pushed to the default branch. A person merges it (or it merges itself once the
  required checks pass, `CODE_FIX_AUTO_MERGE=true`), the repository's pipeline deploys
  it, and when the alarm is back to normal the owner hears "Fixed". Setup:
  [onboarding guide](docs/ONBOARDING.md#code-fixes).
- **The owner hears about it in Slack, in plain words.** Each repository can have one
  Slack channel and one person to tag (**Choose who** on the project). When its alarm goes
  off the channel gets "We're on it"; a disk the agent grew gets "Fixed" with what was
  done; anything it could not fix gets "Not fixed yet: you need to act" with the steps,
  tagging the person. The agent also posts its own findings there. Set `SLACK_TEAM_ID`
  after the Slack admin steps in [the onboarding guide](docs/ONBOARDING.md#slack); it
  does nothing unless `CREW_ENABLED=true`. Changing a project's owner channel moves only
  the agent's own Slack link and never redeploys the agent. `PUT
  /api/repos/<name>/owner` answers `agentSlack`: `none` (no started agent), `linked`,
  `later` (being deployed, follows on its next deploy), `failed` (AWS refused or could
  not be reached; saving again retries) or `unavailable` (Slack is not registered in AWS
  DevOps Agent; the plain messages still arrive).
- **Failed GitHub Actions runs go to the agent of their project.** Each started agent
  gets its own AWS DevOps Agent webhook (an event channel); its secret, which AWS shows
  only once, is kept in Secrets Manager as `<prefix>-crew-webhook-<agent id>`. GitHub
  sends `workflow_run` events to the app's public `POST /hooks/github`, signed with the
  secret `<prefix>-crew-github-webhook` that the app makes (**Connect GitHub Actions**,
  above the projects). A run that ends in `failure`, `timed_out` or `startup_failure` on
  a repository with a started agent becomes an incident for that agent: priority high
  on the default branch, medium elsewhere. Runs from a fork are ignored; the branch name and
  commit message are cut to 200 characters and marked as data, not instructions.
  Everything else is answered and ignored. A
  webhook problem never stops an agent from starting; its next **Save changes** tries
  again, which is also how an agent started before this release gets its webhook. Setup: [onboarding guide](docs/ONBOARDING.md#github-actions-failures).
- **Adding a project** lists the owner's repositories from GitHub. Without code fixes
  the app reads GitHub's public API, so only public repositories are listed; a private
  one is added by name and, when GitHub cannot find it, its number
  (`gh api repos/OWNER/REPO --jq .id`). With code fixes on (`CODE_FIXES_ENABLED=true`)
  the app reads GitHub with the key in `<prefix>-github-fixer`, asking the GitHub App for
  a token that can only read metadata, so private repositories are listed and added by
  name too. `GET /api/github/repos` answers `privateVisible` to say which one it is.
  After a rename on GitHub: take the agent off the old name and save, remove the old
  name, then add the new one and set its Slack channel again. The app refuses the same
  repository under two names.
- **Playbooks** are what an agent can do: the built-in ones in `knowledge/skills`
  (memory, CPU, restarts, latency and errors, databases, queues, failed releases,
  scaling, cost, backups, certificates, security findings, full disks, reviews and
  more) and the team's own, written in the app with *Add your own playbook* (when to
  use it, what to check and do, who to tell). Each says how far it goes: *looks only*,
  *suggests changes* (a pull request with code fixes on, text otherwise) or *fixes
  automatically* (only full disks, with the disk remediation on). Agents investigate
  with read access; no playbook lets them run commands on servers. New agents start
  with the recommended set. A team playbook is stored in the board table, rendered into
  a SKILL.md, and named `team-<title>`; editing it marks the agents that use it for
  Save changes, and it can only be deleted once no agent uses it. `GET/POST
  /api/skills`, `PUT/DELETE /api/skills/<name>`.
- **Sign-in:** a Cognito user pool with invited operators only, their own password
  and an authenticator app code (MFA required). The function URL is public, but every
  API call needs a valid token from that pool.
- **Storage:** one DynamoDB table (board, chat lines kept 30 days), point-in-time
  recovery on.
- **Try it without AWS:** `make crew-dev` runs the same app on
  http://localhost:8787 against a simulated AWS DevOps Agent.
- The bootstrap stack grants the deploy role DynamoDB and Cognito rights, and the
  Lambda boundary the rights the app needs. An environment bootstrapped before the
  crew room needs the bootstrap run again by its AWS administrator first
  ([onboarding](docs/ONBOARDING.md#when-the-admin-must-run-the-bootstrap-again)).
- `scripts/destroy.sh` deletes the crew's Agent Spaces, webhook secrets, Slack topics and
  Amazon Q channel configurations before the stack ([Remove](#remove)).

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

Only symptom alarms should start investigations: user impact (ALB 5xx, no healthy targets,
application errors, pods not ready), and flap-safe (several consecutive periods, one alarm
per problem). Name them with the prefix, for example `symptom-orders-5xx`. In the lab a
flapping alarm caused 7 to 12 extra incidents; the Lambda also skips a new investigation
while one for the same alarm is open (`DEDUP_WINDOW_MINUTES`). While a code fix for the
alarm waits to be merged, no new one starts until 24 hours after the last, and the owner
is reminded at most once a day. Close investigations when
the incident is solved, so a new incident gets its own investigation.

## Operations

| Activity | Frequency |
| --- | --- |
| Review investigations and duplicates | Weekly in the pilot, then monthly |
| Agent hours against budget (`<prefix>-investigation-hours` alarm) | Automatic, e-mail via `ALERT_EMAILS` |
| Agent hours this month: investigations, evaluations and chats together, without pull request reviews (`<prefix>-agent-hours` alarm, `MONTHLY_AGENT_HOURS_ALERT`, 40 by default) | Automatic, e-mail via `ALERT_EMAILS` |
| Any usage type at 80 % of the account's monthly limit; past 100 % the agent stops until next month or a raised quota (`<prefix>-usage-limit` alarm) | Automatic, e-mail via `ALERT_EMAILS` |
| Dead-letter queue (`<prefix>-automation-failures` alarm). To replay an alarm: read the message in the queue, fix the cause, and invoke the function again with the original event | Automatic |
| An alarm that could not reach its project's agent went to the main Agent Space instead (`<prefix>-routing-failures` alarm, crew room on) | Automatic, e-mail via `ALERT_EMAILS` |
| Code fixes (`<prefix>-fixer-errors` alarm, `CODE_FIXES_ENABLED`): a fix run failed, or the hourly check could not handle an open fix. Fix failures do not go to the dead-letter queue | Automatic, e-mail via `ALERT_EMAILS` |
| Tune noisy or flapping alarms | Monthly |
| Review IAM roles and EKS access | Quarterly |
| Update AGENTS.md and skills | On change, through pull requests |

Cost: about USD 0.0083 per second of active agent work (about USD 30 per agent hour), no
fixed fee. The serverless parts cost cents per month. **Pull request reviews are free until
1 February 2027 and billed after that**; AWS does not report them in the usage these alarms
read, so set an AWS Budgets alert too, or turn them off with `GITHUB_CODE_REVIEW=false`.

## Remove

```bash
make destroy
```

This deletes the Agent Space with its investigations, plus everything else in the main
stack, and first what the crew room made itself: its agents' Agent Spaces, its webhook
secrets, its Slack topics and its Amazon Q channel configurations. Anything whose tags it cannot read is
listed before the confirmation and left in place, for the operator to remove by hand.
The bootstrap stack (state bucket, boundaries, CI roles) stays. Its state is in the
bucket under `bootstrap/<prefix>.tfstate`. An account-level GitHub App registration
is removed in the console.

To remove the bootstrap stack too, when no environment of the project is left: Terraform
refuses to delete the state bucket, so take the bucket out of the state first. As the AWS
administrator, right after a `make bootstrap` on the same computer (it prepares the folder
and the variables; in a customer repository, start in `.release`):

```bash
cd terraform/bootstrap
eval "$(aws configure export-credentials --profile customer-admin --format env)"
terraform state rm $(terraform state list | grep '^aws_s3_bucket')
terraform destroy -var-file=../../build/bootstrap.tfvars.json
```

Then empty and delete the bucket by hand in the S3 console.

## Repository layout

```
project.env.example        all settings, documented
Makefile                   entry point (make help); dev.mk adds test and crew-dev
scripts/config.py          validates project.env, renders Terraform inputs
scripts/*.sh               build, bootstrap, deploy, destroy, github-setup
scripts/smoke_test.py      end-to-end test against a deployed stack
scripts/crew_dev.py        the crew room on localhost against a simulated AWS
scripts/package_release.py release bundle, checksum and starter archive
src/devops_agent_lambdas/  alarm_trigger, usage_guard, disk_remediation, fixer (one module
                           each); crew/ (the crew room app and its web/ files); shared
                           modules: projects, incidents, slack, github_app
terraform/bootstrap/       state bucket, boundaries, GitHub OIDC roles
terraform/main/            the agent stack (+ tests/ with mocked providers)
terraform/modules/         secondary-account-role
knowledge/                 AGENTS.md, skills, custom agents
starter/                   the customer repository: VERSION, Makefile, workflows
tests/                     pytest (API calls validated against the real API model,
                           scripts run against stub CLIs)
docs/                      ONBOARDING.md; design/ (the crew room's design system)
.github/workflows/         ci.yml (test + plan), deploy.yml (deploy via OIDC),
                           release.yml (tag vX.Y.Z -> GitHub Release)
```

## Limits and open points

- GitHub App registration (`GITHUB_MODE=app`) is a one-time browser step per AWS account;
  AWS does not offer it through an API. Token mode is fully automated.
- The operator web app is public HTTPS; private access is not documented by AWS. Use
  IAM Identity Center with MFA.
- Agents do not filter personal data from logs. Mask PII in application logs.
- Private EKS API endpoints: verify that the agent can reach them, or add a private connection.
