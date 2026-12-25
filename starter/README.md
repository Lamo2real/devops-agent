# Crew Room for AWS Ops Agent: customer repository

This repository deploys Crew Room for AWS Ops Agent (the AWS service was called AWS DevOps
Agent before) into this organization's own AWS account. Independent product, not made or
endorsed by AWS. The repository does not carry the product's code: `VERSION` pins a published
release, and the workflows download that release, check its sha256 and run it with
this repository's `project.env`. Nothing runs on the vendor's side.

```
VERSION                     release pinned here (the upgrade workflow bumps it)
project.env                 your settings, committed (no secrets: make config refuses them)
Makefile                    make help: every target runs the pinned release
scripts/release.py          downloads and verifies releases, opens upgrade pull requests
.github/workflows/
  ci.yml                    pull requests: verify the release, validate, plan
  deploy.yml                merge to main: deploy the pinned release
  upgrade.yml               weekdays: pull request for a newer release
```

## Set up

**Follow the step-by-step guide:**
[START-HERE.md](https://github.com/Lamo2real/devops-agent/blob/main/docs/START-HERE.md)
(also in `.release/docs/START-HERE.md` after `make fetch`). Every step says what to do,
what you should see, and what to do if you don't. The reference behind it is
`docs/ONBOARDING.md`. In short:

1. Create a **private** repository from this starter (the starter archive attached to
   every release already pins that release in `VERSION`).
2. `make project.env`, fill it in (`DEPLOY_GITHUB_REPOSITORY` is this repository), then
   `make config`. Open a pull request that adds `project.env` and leave it open.
3. The AWS administrator checks out that pull request's branch and runs
   `AWS_PROFILE=customer-admin make bootstrap` once, signed in to `gh`.
4. `make github-setup` connects GitHub Actions, makes the `Verify release` check required
   on `main` and allows auto-merge.
5. Add the secret `UPGRADE_PR_TOKEN` (fine-grained token on this repository with
   Contents, Pull requests and Workflows read/write). Upgrade pull requests opened with it
   start the checks, so patch releases can merge themselves.
6. Close and reopen the pull request from step 2 so its checks run, then merge it: the
   deploy workflow deploys the pinned release. Every later settings change is a pull
   request too.

To keep `project.env` out of the repository instead, add it to `.gitignore`: the workflows
then use the `PROJECT_ENV` variable that `make github-setup` uploads. Rerun it after each
change and start the deploy by hand (*Actions*, *deploy*, *Run workflow*). `make pull-env`
downloads the variable on another computer. In a public repository `PROJECT_ENV` is a secret,
which nobody can download again: keep your own copy of the file.

If the release repository is private, also add the secret `DEVOPS_AGENT_RELEASE_TOKEN`
(read access to its releases). Locally, `gh auth login` is enough.

## Upgrades

`upgrade.yml` looks for a newer release every weekday morning (or run it by hand) and
opens one pull request that changes `VERSION` and the starter files the new release
changed (an edit here to a file the release left alone stays), with the release notes:

| Release | Label | What happens |
| --- | --- | --- |
| Patch (`v1.2.3` → `v1.2.4`) | `auto-merge` | Merges itself once `Verify release` passes (the release, the settings and the plan), then deploys. With `GITHUB_MODE=token` there is no plan: the check stays red and says how to merge it yourself |
| Minor or major, it replaces a file edited here, there is no `UPGRADE_PR_TOKEN`, Help uses another Claude model, or auto-merge could not be turned on | `needs-review` | Waits for someone to review and merge; what the AWS administrator does first for Help, and the workflow changes to make by hand, are listed at the top |
| Changes the bootstrap stack (any level) | `needs-bootstrap` | Never auto-merges. `Verify release` fails until the AWS administrator has run `make bootstrap` on the pull request's branch and removed the label |

A newer release closes the older upgrade pull request. Closing one unmerged skips that
release for good; the next release opens a new one. To roll back, revert the merged
upgrade pull request. When a run fails (for example an
`UPGRADE_PR_TOKEN` that expired or lacks Workflows), it opens the issue *Upgrade check failed*.
