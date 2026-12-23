#!/usr/bin/env bash
# One-time setup per environment: state bucket, permissions boundaries and the
# GitHub Actions OIDC roles. Run with administrator credentials.
#
# The bootstrap state itself lives in the state bucket under
# bootstrap/<project>-<environment>.tfstate, so re-running from a fresh clone
# or another machine is safe, and every environment has its own state.
source "$(dirname "$0")/lib.sh"
need terraform
"${CONFIG[@]}" validate
check_aws_account

mkdir -p "$BUILD"
"${CONFIG[@]}" bootstrap --out "$BUILD/bootstrap.tfvars.json"

# The deploy and plan roles must trust the exact "sub" claim GitHub sends.
# Repositories with immutable subject claims put owner and repo ids in it.
sub_prefix="$(cfg DEPLOY_GITHUB_OIDC_SUB_PREFIX)"
if [[ -z "$sub_prefix" ]] && command -v gh >/dev/null 2>&1; then
  sub_prefix="$(gh api "repos/$(cfg DEPLOY_GITHUB_REPOSITORY)/actions/oidc/customization/sub" \
    --jq 'if .use_default == false then "CUSTOM" else (.sub_claim_prefix // "") end' 2>/dev/null || true)"
  [[ "$sub_prefix" == "CUSTOM" ]] && die "the repository uses a custom OIDC sub claim template; set DEPLOY_GITHUB_OIDC_SUB_PREFIX or restore the default template"
fi
if [[ -z "$sub_prefix" ]]; then
  # No guess: with the wrong prefix GitHub cannot sign in to AWS.
  die "cannot ask GitHub for the OIDC subject format: run gh auth login, or set DEPLOY_GITHUB_OIDC_SUB_PREFIX in project.env"
fi
log "GitHub OIDC subject prefix: $sub_prefix"

DIR="$ROOT/terraform/bootstrap"
TF=(terraform -chdir="$DIR")
OVERRIDE="$DIR/backend_override.tf"   # gitignored (*_override.tf)
bucket="$(cfg STATE_BUCKET)"
key="bootstrap/$(cfg NAME_PREFIX).tfstate"
region="$(cfg AWS_REGION)"

use_s3_backend() {
  cat > "$OVERRIDE" <<HCL
terraform {
  backend "s3" {}
}
HCL
  "${TF[@]}" init -input=false "$@" \
    -backend-config="bucket=$bucket" -backend-config="key=$key" -backend-config="region=$region" \
    -backend-config="encrypt=true" -backend-config="use_lockfile=true"
}

if head="$(aws s3api head-bucket --bucket "$bucket" 2>&1)"; then
  log "state bucket $bucket exists, using s3://$bucket/$key"
  if [[ -s "$DIR/terraform.tfstate" ]]; then
    # An earlier first run stopped before its state was in the bucket: move it now.
    # (Terraform leaves an empty file after a finished move.)
    use_s3_backend -migrate-state -force-copy
    rm -f "$DIR/terraform.tfstate" "$DIR/terraform.tfstate.backup"
  else
    use_s3_backend -reconfigure
  fi
  # Read all of it first: `state list | grep -q` stops Terraform halfway, and now and
  # then that looked like "not ours" and planned to delete the bucket.
  state="$("${TF[@]}" state pull)" || die "cannot read the bootstrap state in s3://$bucket/$key"
  if [[ "$state" == *'"type": "aws_s3_bucket",'* ]]; then
    manage=true    # this environment created the bucket
  else
    manage=false   # another environment of the project owns the bucket
  fi
elif [[ "$head" == *"(404)"* ]]; then
  log "creating state bucket $bucket (first environment of this project)"
  rm -f "$OVERRIDE"
  "${TF[@]}" init -input=false -reconfigure
  manage=true
else
  die "cannot check the state bucket $bucket: $head"
fi

"${TF[@]}" apply -input=false -var-file="$BUILD/bootstrap.tfvars.json" \
  -var="manage_state_bucket=$manage" -var="github_oidc_sub_prefix=$sub_prefix" ${AUTO_APPROVE:+-auto-approve}

if [[ ! -f "$OVERRIDE" ]]; then
  log "moving the bootstrap state into s3://$bucket/$key"
  use_s3_backend -migrate-state -force-copy
  rm -f "$DIR/terraform.tfstate" "$DIR/terraform.tfstate.backup"
fi

deploy_role="$("${TF[@]}" output -raw deploy_role_arn)"
plan_role="$("${TF[@]}" output -raw plan_role_arn)"
cat >&2 <<MSG

Bootstrap done.
  AWS_DEPLOY_ROLE_ARN = $deploy_role
  AWS_PLAN_ROLE_ARN   = $plan_role

Next: connect GitHub Actions in $(cfg DEPLOY_GITHUB_REPOSITORY):
  make github-setup      (uses the gh CLI; or follow README.md by hand)
MSG
