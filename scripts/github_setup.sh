#!/usr/bin/env bash
# Connect the fork's GitHub Actions to the bootstrap roles with the gh CLI:
#   * environment <ENVIRONMENT>, deployable only from DEPLOY_GITHUB_BRANCH
#     (the AWS deploy role trusts only this environment)
#   * repository variables AWS_DEPLOY_ROLE_ARN, AWS_PLAN_ROLE_ARN and
#     PROJECT_ENV (the contents of project.env; rerun after editing it). In a
#     public repository PROJECT_ENV is a secret instead.
#   * a ruleset on DEPLOY_GITHUB_BRANCH: changes only through pull requests
#     that pass the tests (feature branch -> PR -> merge = production deploy)
#   * auto-merge allowed (patch upgrades in a starter repository use it)
# REQUIRED_CHECK names the status check the ruleset requires (default: the
# product repository's "Tests (no AWS)"; the starter passes "Verify release").
# Needs: gh auth login with admin rights on the repository.
source "$(dirname "$0")/lib.sh"
need gh
"${CONFIG[@]}" validate

repo="$(cfg DEPLOY_GITHUB_REPOSITORY)"
env_name="$(cfg ENVIRONMENT)"
branch="$(cfg DEPLOY_GITHUB_BRANCH)"
account="$(cfg AWS_ACCOUNT_ID)"
prefix="$(cfg NAME_PREFIX)"
deploy_role="${AWS_DEPLOY_ROLE_ARN:-arn:aws:iam::$account:role/$prefix-github-deploy}"
plan_role="${AWS_PLAN_ROLE_ARN:-arn:aws:iam::$account:role/$prefix-github-plan}"

log "environment '$env_name' in $repo, deployments only from branch '$branch'"
# GitHub answers 404 when it is new; keep the reviewers and waiting time someone added.
current="$(gh api "repos/$repo/environments/$env_name" 2>/dev/null)" || {
  [[ "$current" == *'"status":"404"'* ]] || die "cannot read the environment $env_name in $repo; try again"
  current=""
}
[[ "$current" == *'"protection_rules"'* ]] || current=""
"$PY" "$ROOT/scripts/github_merge.py" environment <<< "$current" \
  | gh api -X PUT "repos/$repo/environments/$env_name" --input - >/dev/null
existing="$(gh api "repos/$repo/environments/$env_name/deployment-branch-policies" --jq '.branch_policies[] | "\(.id) \(.name) \(.type // "branch")"')"
while read -r id name type; do
  [[ -z "${id:-}" ]] && continue
  if [[ "$name" != "$branch" || "$type" != "branch" ]]; then
    log "removing deployment branch policy '$name'"
    gh api -X DELETE "repos/$repo/environments/$env_name/deployment-branch-policies/$id" >/dev/null
  fi
done <<< "$existing"
if ! grep -q " $branch branch$" <<< "$existing"; then
  gh api -X POST "repos/$repo/environments/$env_name/deployment-branch-policies" \
    -f name="$branch" -f type=branch >/dev/null
fi

log "repository variables"
gh variable set AWS_DEPLOY_ROLE_ARN --repo "$repo" --body "$deploy_role"
gh variable set AWS_PLAN_ROLE_ARN --repo "$repo" --body "$plan_role"
if [[ "$(gh api "repos/$repo" --jq .visibility)" == "public" ]]; then
  # Anyone can read a public repository's logs, and GitHub prints variables there.
  # Settings only: GitHub hides every line of a secret, so a comment line that is just
  # "#" would hide each "#" in the logs.
  log "public repository: project.env goes into the secret PROJECT_ENV"
  grep -Ev '^[[:space:]]*(#|$)' "$ROOT/project.env" | gh secret set PROJECT_ENV --repo "$repo"
  gh variable delete PROJECT_ENV --repo "$repo" >/dev/null 2>&1 || true
else
  gh variable set PROJECT_ENV --repo "$repo" < "$ROOT/project.env"
  # Left from when the repository was public. The workflows would read it first.
  gh secret delete PROJECT_ENV --repo "$repo" >/dev/null 2>&1 || true
fi
if [[ -n "${RUN_SMOKE_TEST:-}" ]]; then
  gh variable set RUN_SMOKE_TEST --repo "$repo" --body "$RUN_SMOKE_TEST"
fi

log "auto-merge allowed (merges only after the required checks pass)"
gh api -X PATCH "repos/$repo" -F allow_auto_merge=true >/dev/null

required_check="${REQUIRED_CHECK:-Tests (no AWS)}"
log "ruleset on '$branch': pull requests with passing tests only"
ruleset_name="production-branch"
ruleset_id="$(gh api "repos/$repo/rulesets" --jq ".[] | select(.name == \"$ruleset_name\") | .id")"
current=""
if [[ -n "$ruleset_id" ]]; then current="$(gh api "repos/$repo/rulesets/$ruleset_id")"; fi
ruleset_body="$("$PY" "$ROOT/scripts/github_merge.py" ruleset "$branch" "$required_check" <<< "$current")"
if [[ -n "$ruleset_id" ]]; then
  gh api -X PUT "repos/$repo/rulesets/$ruleset_id" --input - >/dev/null <<< "$ruleset_body"
else
  gh api -X POST "repos/$repo/rulesets" --input - >/dev/null <<< "$ruleset_body"
fi

cat >&2 <<MSG

GitHub Actions is connected.
  Work on feature branches and open pull requests to '$branch': tests and a
  read-only plan run on the PR, and merging deploys to production.
  Optional: require approvals before each deploy in the '$ruleset_name' ruleset
  (running this again keeps them).
MSG
if [[ "$(cfg GITHUB_MODE)" == "token" ]]; then
  echo "  GITHUB_MODE=token: add the secret with: gh secret set DEVOPS_AGENT_GITHUB_TOKEN --repo $repo --env $env_name" >&2
fi
