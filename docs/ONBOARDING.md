# Customer onboarding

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
| `upgrade.yml` | Weekday mornings | Opens a pull request that bumps `VERSION` when a newer release exists ([upgrades](#upgrades)) |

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
   off for now (step 7).
3. **Bootstrap, as the AWS administrator.** From a clone of the customer repository, with
   admin credentials for the customer account (SSO profiles work):
   ```bash
   AWS_PROFILE=customer-admin make bootstrap
   ```
   This creates the Terraform state bucket, the permissions boundaries and the two
   GitHub Actions roles (deploy and plan). It is the **only** step that needs admin rights,
   because CI must not be able to widen its own permissions.
4. **Connect GitHub Actions** (needs `gh auth login` as an owner of the repository):
   ```bash
   make github-setup
   ```
   This creates the deploy environment, makes `Verify release` a required check on
   `main` and allows auto-merge.
5. **Let upgrades open pull requests:** add the repository secret `UPGRADE_PR_TOKEN`, a
   fine-grained token on the customer repository with *Contents* and *Pull requests*
   read/write. Without it the upgrade pull requests are opened with the default token,
   their checks do not start, and nothing auto-merges.
6. **First deploy:** merge `project.env` (or rely on the `PROJECT_ENV` variable that
   `make github-setup` uploaded) to `main`. Check the run in the Actions tab, then run
   `make smoke-test` once to prove an alarm starts an investigation.
7. **Turn on the features the customer bought**, one pull request each:

   | Feature | Settings in `project.env` | Also needed |
   | --- | --- | --- |
   | Repositories and pull request reviews | `GITHUB_MODE=app`, `GITHUB_OWNER`, `GITHUB_REPOS`, `GITHUB_CODE_REVIEW=true` | GitHub App registered in the AWS console with **Read and write**, installed on the chosen repositories ([README](../README.md#github-access)) |
   | Crew room (web app) | `CREW_ENABLED=true`, `CREW_ADMIN_EMAILS` | Operators accept the invitation e-mail and set up an authenticator app |
   | Full-disk fix | `DISK_REMEDIATION_ENABLED=true`, `FIRST_CONTACT_EMAILS`, optional `OWNER_CONTACTS` | CloudWatch agent `disk_used_percent` alarms named `symptom-…`; tag volumes that may grow `devops-agent-disk-auto-grow=true` and servers `devops-agent-owner=<owner>`; contacts confirm the SNS e-mail |

   | Owner messages in Slack | `SLACK_TEAM_ID` (crew room on) | The steps under [Slack](#slack) |

   If the customer was bootstrapped with an older release, check
   [the bootstrap section](#when-the-admin-must-run-the-bootstrap-again) before merging these.
8. **Hand over:** show the team the crew room (or the operator web app), where alarms
   and owner messages arrive, how to add a repository (`GITHUB_REPOS` or the crew room),
   and the upgrade pull requests.

## Slack

Each repository in the crew room gets one Slack channel, and optionally one person to tag.
That channel hears, in plain words, when an alarm of that project goes off ("We're on
it"), when it is fixed ("Fixed"), and when a person has to act ("Not fixed yet: you
need to act"). Messages of one alarm stay in one thread. No Slack token is stored
anywhere: AWS posts the messages.

The Slack workspace admin does this once:

1. **Let AWS post plain messages:** in the AWS console, open *Amazon Q Developer in chat
   applications*, choose *Configure new client*, *Slack*, and allow it in the workspace.
   Copy the **workspace ID** it shows (starts with `T`) into `SLACK_TEAM_ID` in
   `project.env` and merge.
2. **Let the agents talk in Slack:** in the AWS console, open *AWS DevOps Agent*,
   *Capabilities*, *Communications*, register *Slack* and allow it in the same workspace.
   Optional: without it, the plain messages still arrive, but the agent does not post its
   own findings.
3. **In each owner channel**, type `/invite @Amazon Q` (and invite the *AWS DevOps Agent*
   app if step 2 was done).

Then, in the crew room, press **Set owner** on a repository, paste the channel ID (in
Slack: click the channel name, it is at the bottom of *About*, like `C0123ABCD`) and,
optionally, a member ID (in Slack: the person's profile, the ⋮ menu, *Copy member ID*).
Press **Send test message**: it should be in the channel within a minute.

Alarms only reach a channel when the alarm, or the resource it watches, carries the tag
`devops-agent-repo=<repository>` (see the README).

## Upgrades

Nobody edits `VERSION` by hand. `upgrade.yml` opens one pull request for the newest
release, with the notes of every release it skips:

| Release | Label | What happens |
| --- | --- | --- |
| Patch (`v1.2.3` → `v1.2.4`) | `auto-merge` | Merges itself once `Verify release` passes; the merge deploys it |
| Minor or major | `needs-review` | The team lead reviews the notes and merges |
| Changes the bootstrap stack (any level) | `needs-bootstrap` | **Never auto-merges.** The pull request says so at the top, and `Verify release` fails until the AWS administrator has run the bootstrap and removed the label |

A newer release closes the older upgrade pull request. Closing one unmerged skips that
release; the next release opens a new one. To roll back, revert the merged upgrade
pull request: the deploy goes back to the previous release.

## When the admin must run the bootstrap again

The deploy role can only do what the bootstrap stack allows. When a release adds a new
kind of AWS resource, the bootstrap stack grows too, and the AWS administrator runs step 3
again (same command, safe to repeat; it brings the roles up to date):

```bash
AWS_PROFILE=customer-admin make bootstrap
```

Run it **before** merging the pull request that turns the feature on, or the upgrade pull
request labelled `needs-bootstrap`: check out that pull request's branch, so the bootstrap
of the new release is applied, then remove the label. Releases that need it say so in their
notes; the release workflow detects any change to the bootstrap stack
(`terraform/bootstrap`, `scripts/bootstrap.sh`) and the upgrade pull request carries it. So far:

| Release | Needs a new bootstrap for |
| --- | --- |
| Crew room | `CREW_ENABLED=true` (DynamoDB table, Cognito sign-in, agent management) |
| Full-disk fix | `DISK_REMEDIATION_ENABLED=true` (SSM documents, snapshot and resize of tagged volumes) |
| Alarms per project | Finding which repository an alarm belongs to (tag lookups) |
| Owner messages in Slack | `SLACK_TEAM_ID` (SNS topics and Amazon Q channel configurations) |

**Forgot it?** What already runs keeps working: the deploy fails with `AccessDenied`
(for example on `cognito-idp:CreateUserPool` or `ssm:CreateDocument`) while creating the
new feature, which may then be half created. Run the bootstrap, then re-run the failed
deploy job in GitHub Actions; it finishes the rest.

## Checklist

- [ ] Private repository created from the latest starter archive
- [ ] `project.env` filled in, `make config` passes
- [ ] `make bootstrap` run by the AWS administrator
- [ ] `make github-setup` run, deploy environment approved
- [ ] `UPGRADE_PR_TOKEN` secret added
- [ ] First deploy green, `make smoke-test` passed
- [ ] GitHub App installed with Read and write on the chosen repositories
- [ ] Optional features turned on (bootstrap re-run first if the release needs it)
- [ ] Contacts confirmed their SNS subscription e-mails
- [ ] Team shown where alarms, reviews, owner messages and upgrade pull requests appear
