# Customer onboarding

Everything runs in the customer's own AWS account and GitHub organization. This guide
lists who does what, in order. Plan about one hour with the customer's AWS administrator
and GitHub organization owner on the call.

## Who is needed

| Role | Needed for | How often |
| --- | --- | --- |
| **AWS administrator** of the customer account | Bootstrap (step 3), and again when a release says so ([below](#when-the-admin-must-run-the-bootstrap-again)) | Once, then rarely |
| **GitHub organization owner** | Installing the AWS DevOps Agent GitHub App, approving the fork's environment | Once |
| **Team lead / product owner** | Choosing repositories, owners and contacts | Once, then as the team changes |

After onboarding, every change ships through pull requests to `main`; GitHub Actions
deploys with keyless OIDC roles. Nobody needs AWS credentials for day-to-day work.

## Steps

1. **Fork** the product repository into the customer's GitHub organization.
2. **Fill in `project.env`** (copy `project.env.example`) with the customer:
   account, region, `DEPLOY_GITHUB_REPOSITORY` (the fork) and the alert e-mails. Check it
   with `make config`. Optional features stay off for now (step 6).
3. **Bootstrap, as the AWS administrator.** From a clone of the fork, with admin
   credentials for the customer account (SSO profiles work):
   ```bash
   AWS_PROFILE=customer-admin make bootstrap
   ```
   This creates the Terraform state bucket, the permissions boundaries and the two
   GitHub Actions roles (deploy and plan). It is the **only** step that needs admin rights,
   because CI must not be able to widen its own permissions.
4. **Connect GitHub Actions** (needs `gh auth login` as an owner of the fork):
   ```bash
   make github-setup
   ```
5. **First deploy:** commit `project.env` and merge it to `main`. Check the run in the
   fork's Actions tab, then run `make smoke-test` once to prove an alarm starts an
   investigation.
6. **Turn on the features the customer bought**, one pull request each:

   | Feature | Settings in `project.env` | Also needed |
   | --- | --- | --- |
   | Repositories and pull request reviews | `GITHUB_MODE=app`, `GITHUB_OWNER`, `GITHUB_REPOS`, `GITHUB_CODE_REVIEW=true` | GitHub App registered in the AWS console with **Read and write**, installed on the chosen repositories ([README](../README.md#github-access)) |
   | Crew room (web app) | `CREW_ENABLED=true`, `CREW_ADMIN_EMAILS` | Operators accept the invitation e-mail and set up an authenticator app |
   | Full-disk fix | `DISK_REMEDIATION_ENABLED=true`, `FIRST_CONTACT_EMAILS`, optional `OWNER_CONTACTS` | CloudWatch agent `disk_used_percent` alarms named `symptom-…`; tag volumes that may grow `devops-agent-disk-auto-grow=true` and servers `devops-agent-owner=<owner>`; contacts confirm the SNS e-mail |

   If the customer was bootstrapped with an older release, check the next section before
   merging these.
7. **Hand over:** show the team the crew room (or the operator web app), where alarms
   and owner messages arrive, and how to add a repository (`GITHUB_REPOS` or the crew room).

## When the admin must run the bootstrap again

The deploy role can only do what the bootstrap stack allows. When a release adds a new
kind of AWS resource, the bootstrap stack grows too, and the AWS administrator runs step 3
again (same command, safe to repeat; it brings the roles up to date):

```bash
AWS_PROFILE=customer-admin make bootstrap
```

Run it **before** merging the pull request that turns the feature on. Releases that need it
say so in their notes. So far:

| Release | Needs a new bootstrap for |
| --- | --- |
| Crew room | `CREW_ENABLED=true` (DynamoDB table, Cognito sign-in, agent management) |
| Full-disk fix | `DISK_REMEDIATION_ENABLED=true` (SSM documents, snapshot and resize of tagged volumes) |

**Forgot it?** What already runs keeps working: the deploy fails with `AccessDenied`
(for example on `cognito-idp:CreateUserPool` or `ssm:CreateDocument`) while creating the
new feature, which may then be half created. Run the bootstrap, then re-run the failed
deploy job in GitHub Actions; it finishes the rest.

## Checklist

- [ ] Fork created in the customer's organization
- [ ] `project.env` filled in, `make config` passes
- [ ] `make bootstrap` run by the AWS administrator
- [ ] `make github-setup` run, deploy environment approved
- [ ] First deploy green, `make smoke-test` passed
- [ ] GitHub App installed with Read and write on the chosen repositories
- [ ] Optional features turned on (bootstrap re-run first if the release needs it)
- [ ] Contacts confirmed their SNS subscription e-mails
- [ ] Team shown where alarms, reviews and owner messages appear
