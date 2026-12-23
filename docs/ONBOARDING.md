# Customer onboarding: the reference

**Setting up for the first time? Follow [START-HERE.md](START-HERE.md) instead.** It walks
through every step in order, in plain words. This page has the details behind each step
and the extras (Slack, GitHub Actions failures, code fixes, upgrades).

Everything runs in the customer's own AWS account and GitHub organization. This guide
lists who does what, in order. Plan about one hour with the customer's AWS administrator
and GitHub organization owner on the call.

## Who is needed

| Role | Needed for | How often |
| --- | --- | --- |
| **AWS administrator** of the customer account | Bootstrap (step 3), and again when a release says so ([below](#when-the-admin-must-run-the-bootstrap-again)) | Once, then rarely |
| **GitHub organization owner** | Installing the AWS DevOps Agent GitHub App, creating the customer repository and its environment | Once |
| **Team lead / product owner** | Choosing repositories, owners and contacts; reviewing minor and major upgrades | Once, then as the team changes |

After onboarding, every change ships through pull requests to `main`; GitHub Actions
deploys with keyless OIDC roles. Nobody needs AWS credentials for day-to-day work.

## What the customer gets

Customers do not fork the product. They get a **starter repository**: `project.env`, a
`VERSION` file that pins a published release, and three workflows. The release (Terraform,
scripts, skills and the prebuilt Lambda package, one archive with a sha256) is downloaded
by every workflow run and checked against the checksum pinned in `VERSION`:

| Workflow | When | What |
| --- | --- | --- |
| `ci.yml` | Pull requests | Downloads and verifies the pinned release (`Verify release`, the required check), validates `project.env`, read-only plan |
| `deploy.yml` | Merge to `main` | Deploys the pinned release |
| `upgrade.yml` | Weekday mornings | Opens a pull request that bumps `VERSION` and updates the starter files when a newer release exists ([upgrades](#upgrades)) |

The starter archive is attached to every release as `devops-agent-starter-vX.Y.Z.tar.gz`
with `VERSION` already pinned to that release; its source is [`starter/`](../starter).

## Steps

1. **Create the customer repository**, private, in the customer's GitHub organization,
   from the starter archive of the latest release
   ([releases](https://github.com/Lamo2real/devops-agent/releases)):
   ```bash
   gh release download --repo Lamo2real/devops-agent --pattern 'devops-agent-starter-*.tar.gz'
   ```
   Unpack it, `git init`, commit, and push it to the new repository.
2. **Fill in `project.env`** with the customer: `make project.env` creates it from the
   release's documented example. Set account, region, `DEPLOY_GITHUB_REPOSITORY` (the new
   repository) and the alert e-mails. Check it with `make config`. Optional features stay
   off for now (step 7). Then open a pull request that adds it, and leave it open until
   step 6:
   ```bash
   git switch -c settings && git add project.env && git commit -m "Add the settings"
   git push -u origin settings && gh pr create --fill
   ```
   The file is committed, because the repository is private and it holds no secrets
   (`make config` refuses values that look like keys or tokens).
3. **Bootstrap, as the AWS administrator.** From a clone of the customer repository, on
   the branch of that pull request, with admin credentials for the customer account (SSO
   profiles work):
   ```bash
   git fetch && git checkout settings
   AWS_PROFILE=customer-admin make bootstrap
   ```
   This creates the Terraform state bucket, the permissions boundaries and the two
   GitHub Actions roles (deploy and plan). It is the **only** step that needs admin rights,
   because CI must not be able to widen its own permissions. It also needs `gh auth login`
   with an account that can read the repository, or a
   [setting instead](#bootstrap-without-github-access).
4. **Connect GitHub Actions** (needs `gh auth login` as an owner of the repository):
   ```bash
   make github-setup
   ```
   This creates the deploy environment, makes `Verify release` a required check on
   `main`, allows auto-merge and stores `project.env` in the repository variable
   `PROJECT_ENV` too (a secret if the repository is public; the workflows use it only when the file is not committed).
5. **Let upgrades open pull requests:** add the repository secret `UPGRADE_PR_TOKEN`, a
   fine-grained token on the customer repository with *Contents*, *Pull requests* and
   *Workflows* read/write. Without it, upgrade pull requests are opened with the default
   token: their checks do not start, nothing auto-merges, and changed workflow files are
   left out for someone to copy by hand. The default token can only open them at all when *Settings, Actions, General,
   Allow GitHub Actions to create and approve pull requests* is on. The token expires (a
   year at most): the upgrade run then fails and opens the issue *Upgrade check failed*.
   Create a new token and update the secret.
6. **First deploy:** the pull request from step 2 is ready now. Its checks ran before
   GitHub Actions was connected, so close and reopen it to run `Verify release` and the
   read-only plan again; merging it deploys. Follow the run in the Actions tab. (If
   `project.env` is already on `main`, start the first deploy by hand: *Actions*,
   *deploy*, *Run workflow*.) Then run `make smoke-test` once, with credentials for the
   customer account, to prove an alarm starts an investigation.
7. **Turn on the features the customer bought**, one pull request each: change
   `project.env`, check the plan on the pull request, merge to deploy.

   | Feature | Settings in `project.env` | Also needed |
   | --- | --- | --- |
   | Repositories and pull request reviews | `GITHUB_MODE=app`, `GITHUB_OWNER`, `GITHUB_REPOS`, `GITHUB_CODE_REVIEW=true` | GitHub App registered in the AWS console with **Read and write**, installed on the chosen repositories ([README](../README.md#github-access)) |
   | Crew room (web app) | `CREW_ENABLED=true`, `CREW_ADMIN_EMAILS` | Operators accept the invitation e-mail and set up an authenticator app |
   | Full-disk fix | `DISK_REMEDIATION_ENABLED=true`, `FIRST_CONTACT_EMAILS`, optional `OWNER_CONTACTS` | CloudWatch agent `disk_used_percent` alarms named `symptom-…`; tag volumes that may grow `devops-agent-disk-auto-grow=true` and servers `devops-agent-owner=<owner>`; contacts confirm the SNS e-mail |
   | Owner messages in Slack | `SLACK_TEAM_ID` (does nothing unless `CREW_ENABLED=true`) | The steps under [Slack](#slack) |
   | Code fixes as pull requests | `CODE_FIXES_ENABLED=true`, optional `CODE_FIX_AUTO_MERGE` (crew room on, `GITHUB_OWNER`) | The steps under [Code fixes](#code-fixes) |
   | Failed GitHub Actions runs to the project's agent | None (crew room on, `GITHUB_OWNER`) | The steps under [GitHub Actions failures](#github-actions-failures) |

   Check [the bootstrap section](#when-the-admin-must-run-the-bootstrap-again) first: some
   features need the bootstrap run again, and some are not in a release yet.
8. **Hand over:** show the team the crew room (or the operator web app), where alarms
   and owner messages arrive, how to add a repository (`GITHUB_REPOS` or the crew room),
   and the upgrade pull requests.

## Crew room sign-in

Operators are invited by e-mail with a temporary password, valid 7 days. On the first
sign-in they choose a password and scan a picture with an authenticator app (MFA is
required). The AWS administrator handles the rest with the AWS CLI, using the pool ID:

```bash
POOL=$(aws cognito-idp list-user-pools --max-results 60 \
  --query "UserPools[?Name=='<name prefix>-crew'].Id" --output text)
```

- **Invitation expired or lost:** send it again (a new temporary password, valid 7 days):
  ```bash
  aws cognito-idp admin-create-user --user-pool-id "$POOL" --username <email> \
    --message-action RESEND --desired-delivery-mediums EMAIL
  ```
- **Forgot the password:** *Forgot your password?* on the sign-in screen e-mails a code.
  It needs a verified e-mail; invited operators have one.
- **Lost or new phone** (the app says *Ask your admin to reset your sign-in code*):
  delete and re-invite the user. They then sign in with the new temporary password and
  scan a new picture. Keep the address in `CREW_ADMIN_EMAILS`.
  ```bash
  aws cognito-idp admin-delete-user --user-pool-id "$POOL" --username <email>
  aws cognito-idp admin-create-user --user-pool-id "$POOL" --username <email> \
    --user-attributes Name=email,Value=<email> Name=email_verified,Value=true \
    --desired-delivery-mediums EMAIL
  ```

## Playbooks

Playbooks are what an agent can do. Operators pick them per agent on its Setup tab;
*Use recommended* picks the starting set. A team adds its own in two ways:

- **In the app** (no deploy): *Add your own playbook* on any agent's Setup tab. Give it
  a name, when to use it (the alarm or symptom), what to check and do, and who to tell,
  and choose *Looks and explains* or *Suggests a change*. *What the agent reads* shows
  the exact text. Agents get it once it is picked and saved; after an edit, the agents
  using it show *Save changes*.
- **As a file** (for every customer, through a pull request): a folder
  `knowledge/skills/<name>/SKILL.md` with this frontmatter, then the steps in Markdown:

  ```markdown
  ---
  name: stuck-workers
  description: Playbook for stuck queue workers (orders queue older than 10 minutes). Find the stuck worker and why.
  title: Find stuck workers
  summary: When the orders queue backs up, finds which worker is stuck and why.
  group: Data and queues
  acts: looks
  ---
  ```

  Keep the values on one line without `: ` or ` #`. `make test` refuses an unknown
  group or `acts`, and a description over 1024 characters.

Agents investigate with read access. No playbook lets them run commands on servers;
they say what a person should do, or propose a change for a person to approve.

## Slack

Each repository in the crew room gets one Slack channel, and optionally one person to tag.
That channel hears, in plain words, when an alarm of that project goes off ("We're on
it"), when it is fixed ("Fixed"), and when a person has to act ("Not fixed yet: you
need to act"). Messages of one alarm are grouped in one thread when the channel allows
it; if they are not, type `@Amazon Q preferences` in the channel and allow updates in a
thread. No Slack token is stored anywhere: AWS posts the messages.

The Slack workspace admin does this once:

1. **Let AWS post plain messages:** in the AWS console, open *Amazon Q Developer in chat
   applications*, choose *Configure new client*, *Slack*, and allow it in the workspace.
   Copy the **workspace ID** it shows (starts with `T`) into `SLACK_TEAM_ID` in
   `project.env` and merge.
2. **Let the agents talk in Slack:** in the AWS console, open *AWS Ops Agent*
   (formerly AWS DevOps Agent), open an Agent Space, *Capabilities*, *Communications*, choose
   *Add*, register *Slack* and allow it in the same workspace.
   Optional: without it, the plain messages still arrive, but the agent does not post its
   own findings.
3. **In each owner channel**, type `/invite @Amazon Q`. If step 2 was done, also invite the
   agent's app for your region: type `/invite @AWS Ops Agent` and pick the one with your
   region in its name, like *AWS Ops Agent - EU (Frankfurt)*.

Then, in the crew room, press **Choose who** on a project (**Change** once a channel is
set), paste the channel ID (in Slack: click the channel name, it is at the bottom of
*About*, like `C0123ABCD`) and, optionally, a member ID (in Slack: the person's profile,
the ⋮ menu, *Copy member ID*). Press **Send a test message**: it should be in the channel
within a minute.

If step 2 was done, AWS also posts an **AWS Ops Agent authorization request** in the channel.
Check that it shows your AWS account number and press **Authorize**. Until someone does, the
agent's own findings do not appear there; the plain messages do.

Alarms only reach a channel when the alarm, or the resource it watches, carries the tag
`devops-agent-repo=<repository>` (see the README).

When Slack set-up fails, the crew room tells the operator who to ask:

| The crew room says | The admin does |
| --- | --- |
| *Ask whoever set up the crew room to connect your Slack workspace* | Step 1 above: `SLACK_TEAM_ID` in `project.env` (with `CREW_ENABLED=true`), merge to deploy |
| *Ask your AWS administrator to update its permissions* | Runs the bootstrap again ([below](#when-the-admin-must-run-the-bootstrap-again)), then re-runs the deploy |
| *We couldn't connect that channel. Check that @Amazon Q is in the channel* | Steps 1 and 3 above |

## GitHub Actions failures

With the crew room on, a failed workflow run goes to the agent on its repository, which
starts finding out what went wrong. GitHub sends the runs to the crew room through the
webhook of a GitHub App in the organization: the code fixes App
([below](#code-fixes)) or a new one with only the permission below. A GitHub
organization owner does this once:

1. In the crew room, press **Connect GitHub Actions** (above the projects). It shows the
   **Webhook URL**; press **Create secret** and keep the page open (the secret is shown
   once; **Replace secret** makes a new one, and alerts stop until GitHub has it).
2. In GitHub: the organization's *Settings, Developer settings, GitHub Apps*, the App,
   *Edit*. Under *Webhook*, tick *Active*, paste the Webhook URL and the secret.
3. Under *Permissions*, set **Repository permissions: Actions: Read-only**. Under
   *Subscribe to events*, tick **Workflow runs**. Save, then accept the new permission
   where the App is installed (*Settings, GitHub Apps, Configure*). The App must be
   installed on the repositories whose runs should arrive.

GitHub then pings the crew room; reopen the dialog and it says *Connected*. From then on
a run that fails, times out or cannot start goes to the project's agent, as an incident
with the run's link, commit and who started it (high priority on the default branch,
medium on others). Runs on projects without a started agent are ignored, and so are runs from forks, so a
stranger's pull request never starts an investigation. An agent started
before this release gets its webhook the next time a change to it is saved; until then
its project card has no *GitHub Actions failures go to* line. GitHub lists every
delivery and its answer under the App's *Advanced* tab; one AWS refused is marked failed
there and can be sent again with *Redeliver*.

## Code fixes

With code fixes on, an alarm of a project ends in a fix, not just a finding:

1. The alarm goes off; the agent on that repository investigates it (Slack: "We're on it").
2. When it knows the cause, it is asked for the smallest change in that repository
   that fixes it, as a raised Terraform setting (a bigger disk, more memory, a longer
   timeout, more capacity; the list is below). Other fixes, such as a bug in the code,
   come to the owner as steps to take.
3. The change is checked against fixed rules, put on a new branch
   `devops-agent/fix-…` and opened as a **pull request** to the default branch.
   Slack: "Fix ready: please check it", with the link.
4. A person checks it and presses **Merge** (or, with `CODE_FIX_AUTO_MERGE=true`, it
   merges itself once the repository's required checks pass). The repository's own
   pipeline puts it live.
5. When the fix is merged and the alarm is back to normal, Slack says **Fixed**. Check
   that your pipeline finished putting it live.
6. When it gets stuck, Slack says so once: the fix is merged but the alarm is still on a few
   hours later, or a fix that should merge itself has not (a failed check, for example).

When there is no code fix (a one-off spike, a problem elsewhere, a decision only a
person can make), Slack says so, with the steps to take. When AWS joins an alarm to
another one with the same cause, the message points to that one. After the disk fix made
a disk bigger, a code fix never proposes a smaller size than it has now.

**Safety.** Nothing is ever written to the default branch. The agent never gets a
GitHub write key: the fixer holds it, limited to the alarm's own repository, and only
opens `devops-agent/fix-*` branches. A fix may only **raise one of these settings,
written directly in a resource block of a Terraform `.tf` file**, to at most 4 times its
value (never from 0), or set a bigger instance size of the same kind (at most 4 times):

| Resource | Settings |
|---|---|
| `aws_ebs_volume` | `size`, `iops`, `throughput` |
| `aws_instance` | `instance_type`, `root_block_device.volume_size`, `ebs_block_device.volume_size` |
| `aws_launch_template` | `instance_type`, `block_device_mappings.ebs.volume_size` |
| `aws_lambda_function` | `memory_size`, `timeout`, `ephemeral_storage.size` |
| `aws_db_instance` | `allocated_storage`, `max_allocated_storage`, `instance_class`, `iops` |
| `aws_rds_cluster_instance` | `instance_class` |
| `aws_ecs_task_definition` / `aws_ecs_service` | `cpu`, `memory` / `desired_count` |
| `aws_autoscaling_group` / `aws_appautoscaling_target` | `max_size`, `desired_capacity` / `max_capacity` |
| `aws_elasticache_cluster` / `_replication_group` | `node_type`, `num_cache_nodes` / `node_type` |
| `aws_dynamodb_table` | `read_capacity`, `write_capacity` |
| `aws_sqs_queue` | `visibility_timeout_seconds` |
| `aws_opensearch_domain` | `cluster_config.instance_type`, `cluster_config.instance_count`, `ebs_options.volume_size` |
| `aws_eks_node_group` | `disk_size`, `scaling_config.desired_size`, `scaling_config.max_size` |
| `aws_kinesis_stream` | `shard_count` |

It cannot add or remove a line, and never changes variables, locals, maps, scripts,
alarm thresholds, permissions, network rules, code or the pipeline, because the fix
branch's own checks run before anyone reviews it. Anything else comes to the owner as
steps to take. At most two fixes per alarm a week (a fix needed again soon did not work, so a person should look); while one waits to be merged, no second one is opened. The pull request and Slack list the exact values changed, from the diff itself.

**Auto-merge** puts an AI-written change live without a person, only gated by the
repository's required checks. Turn it on only where those checks include a Terraform
plan review you trust, or require an approving review in the branch protection (then
auto-merge waits for it).

**Set up once, as a GitHub organization owner:**

1. Create a GitHub App in the organization (*Settings, Developer settings, GitHub Apps,
   New GitHub App*): any name, no webhook yet ([GitHub Actions failures](#github-actions-failures) adds one), **Repository permissions: Contents: Read and
   write, Pull requests: Read and write** (Metadata: Read is added by GitHub). Nothing else.
2. Install it. Two choices, both safe:
   - *All repositories*: operators then pick repositories themselves in the crew room,
     private ones included, with no GitHub step each time. The fixer still writes only to a repository that has a
     crew agent on it, only for that repository's own alarms, with a token limited to that
     one repository, and only to `devops-agent/fix-*` branches.
   - *Only select repositories*: the strictest choice. Add each repository here before it
     goes on the crew room map; otherwise its fixes stop and the owner is asked in Slack to
     check the GitHub App.
3. Generate a private key (a `.pem` file) and note the App ID.
4. After the deploy that turns `CODE_FIXES_ENABLED` on, the AWS administrator puts both
   in the secret `<name prefix>-github-fixer`, in the AWS console (*Secrets Manager*,
   that secret, *Retrieve secret value*, *Set secret value*, *Plaintext*):
   ```json
   {"app_id": "123456", "private_key": "-----BEGIN RSA PRIVATE KEY-----\n...\n-----END RSA PRIVATE KEY-----\n"}
   ```
   The key never goes through Terraform, CI or this repository. A fine-grained token
   with the same two permissions also works: `{"token": "github_pat_..."}`.
5. To let fixes merge by themselves, protect the default branch with required checks
   and allow auto-merge in each repository, then set `CODE_FIX_AUTO_MERGE=true`.

The crew room reads the same secret to list the repositories in **Add a project**.
For that it asks the App for a token that can only read Metadata, never Contents or
pull requests (a token is used as it is), so private repositories are listed and added by name, with no number to
look up. Within five minutes of the key being put in, the crew room uses it. Until then,
and without code fixes, it lists public repositories only and asks for the number of a
private one GitHub cannot show it.

Each repository's Terraform should tag what it deploys `devops-agent-repo=<repository>`
(README), or its alarms never reach its agent.

## Upgrades

Nobody edits `VERSION` by hand. `upgrade.yml` opens one pull request for the newest
release, with the notes of every release it skips. It also updates, adds or deletes the
starter files (`Makefile`, `scripts/release.py`, `.gitignore`, `README.md`, the workflows)
that the new release changed, and lists them. A local edit to a file the release left
alone stays as it is:

| Release | Label | What happens |
| --- | --- | --- |
| Patch (`v1.2.3` → `v1.2.4`) | `auto-merge` | Merges itself once `Verify release` passes; the merge deploys it |
| Minor or major, it replaces a starter file edited in this repository, or it could not include workflow files (no `UPGRADE_PR_TOKEN`) | `needs-review` | The team lead reviews the notes (carries over the edit, or makes the workflow changes the pull request lists at the top) and merges |
| Changes the bootstrap stack (any level) | `needs-bootstrap` | **Never auto-merges.** The pull request says so at the top, and `Verify release` fails until the AWS administrator has run the bootstrap and removed the label |

A newer release closes the older upgrade pull request. Closing one unmerged skips that
release; the next release opens a new one. To roll back, revert the merged upgrade
pull request: the deploy goes back to the previous release.

Repositories created from the v1.0.0 starter only get `VERSION` bumped: their
`scripts/release.py` predates starter updates. Copy the starter files of the next release
over once ([how](START-HERE.md#repositories-made-from-v100)); from then on upgrades keep
them current.

## When the admin must run the bootstrap again

The deploy role can only do what the bootstrap stack allows. When a release adds a new
kind of AWS resource, the bootstrap stack grows too, and the AWS administrator runs step 3
again (same command, safe to repeat; it brings the roles up to date):

```bash
AWS_PROFILE=customer-admin make bootstrap
```

Run it **before** merging the pull request that turns the feature on, or the upgrade pull
request labelled `needs-bootstrap`: check out that pull request's branch (`git fetch && git
checkout <branch>`; `make pull-env` first if `project.env` is not committed), so the
bootstrap of the new release is applied, then remove the label. Releases that need it say
so in their notes; the release workflow detects any change to the bootstrap stack
(`terraform/bootstrap`, `scripts/bootstrap.sh`, `scripts/lib.sh`, and what
`scripts/config.py` renders for it from the example settings, in every GitHub mode and
with an existing OIDC provider) and the upgrade pull request carries it. So far:

| Feature | Needs a new bootstrap for | Released in |
| --- | --- | --- |
| Crew room | `CREW_ENABLED=true` (DynamoDB table, Cognito sign-in, agent management) | v1.0.0 |
| Full-disk fix | `DISK_REMEDIATION_ENABLED=true` (SSM documents, snapshot and resize of tagged volumes) | v1.0.0 |
| Alarms per project | Finding which repository an alarm belongs to (tag lookups) | v1.1.0 |
| Owner messages in Slack | `SLACK_TEAM_ID` (SNS topics and Amazon Q channel configurations) | v1.1.0 |
| Code fixes | `CODE_FIXES_ENABLED=true` (the secret for the GitHub App key) | v1.1.0 |
| Crew room on CloudFront | `CREW_CDN_ENABLED=true` (a CloudFront distribution tagged `devops-agent-crew=<prefix>`) | v1.1.0 |
| GitHub Actions failures | Crew room on (the webhook secrets the app keeps in Secrets Manager, `<prefix>-crew-*`) | v1.1.0 |
| Tighter permissions | Everyone, once: CI and the agent roles can do less than before | v1.2.0 |
| Switches the bootstrap knows | Changing `DISK_REMEDIATION_ENABLED` or `CREW_CDN_ENABLED`, before that change is merged | v1.2.0 |

A customer on a release can only turn on what that release has. Customers upgrading from
v1.0.0 to v1.1.0 run the bootstrap again before merging the upgrade (it is labelled
`needs-bootstrap`).

**Forgot it?** What already runs keeps working: the deploy fails with `AccessDenied`
(for example on `cognito-idp:CreateUserPool` or `ssm:CreateDocument`) while creating the
new feature, which may then be half created. Run the bootstrap, then re-run the failed
deploy job in GitHub Actions; it finishes the rest. The full-disk fix is the exception: the
deploy is green, but no disk is grown (the owner gets "automatic fix failed") until the
bootstrap is run.

### Bootstrap without GitHub access

The AWS roles trust the exact name GitHub sends for the repository, and newer repositories
have ID numbers in it. `make bootstrap` asks GitHub for it, and stops when `gh` is missing
or not signed in. An administrator without a GitHub account asks someone who can read the
repository to run this (with the real owner and name):

```bash
gh api repos/<owner>/<repo>/actions/oidc/customization/sub --jq .sub_claim_prefix
```

Put the answer in `DEPLOY_GITHUB_OIDC_SUB_PREFIX` in `project.env`; an empty answer means
`repo:<owner>/<repo>`. Then run the bootstrap.

## Checklist

- [ ] Private repository created from the latest starter archive
- [ ] `project.env` filled in, `make config` passes, pull request with it opened
- [ ] `make bootstrap` run by the AWS administrator
- [ ] `make github-setup` run, deploy environment created
- [ ] `UPGRADE_PR_TOKEN` secret added (Contents, Pull requests, Workflows), its expiry noted
- [ ] That pull request merged, first deploy green, `make smoke-test` passed
- [ ] GitHub App installed with Read and write on the chosen repositories
- [ ] Optional features turned on (bootstrap re-run first if the release needs it)
- [ ] Contacts confirmed their SNS subscription e-mails
- [ ] Team shown where alarms, reviews, owner messages and upgrade pull requests appear
