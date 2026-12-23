#!/usr/bin/env bash
# Deploy (or plan) the main stack from project.env.
#   scripts/deploy.sh          plan + apply (asks for confirmation)
#   PLAN_ONLY=1 scripts/deploy.sh
#   AUTO_APPROVE=1 scripts/deploy.sh   (CI)
source "$(dirname "$0")/lib.sh"
need terraform
"${CONFIG[@]}" validate
check_aws_account

if [[ "$(cfg GITHUB_MODE)" == "token" ]]; then
  if [[ -z "${DEVOPS_AGENT_GITHUB_TOKEN:-}" && -n "${PLAN_ONLY:-}" && -n "${CI:-}" ]]; then
    # Pull requests never get the token, and the plan role cannot read the
    # state that holds it. The deploy job plans and applies instead.
    log "GITHUB_MODE=token: pull request plan skipped (the deploy job plans with the token)"
    exit 0
  fi
  [[ -n "${DEVOPS_AGENT_GITHUB_TOKEN:-}" ]] || die "GITHUB_MODE=token: export DEVOPS_AGENT_GITHUB_TOKEN"
  export TF_VAR_github_token="$DEVOPS_AGENT_GITHUB_TOKEN"
fi

"$ROOT/scripts/build_lambda.sh"
mkdir -p "$BUILD"
"${CONFIG[@]}" backend --out "$BUILD/backend.hcl"
"${CONFIG[@]}" tfvars  --out "$BUILD/terraform.tfvars.json"

bucket="$(cfg STATE_BUCKET)"
aws s3api head-bucket --bucket "$bucket" >/dev/null 2>&1 \
  || die "state bucket $bucket not found. Run: make bootstrap"

TF=(terraform -chdir="$ROOT/terraform/main")
"${TF[@]}" init -input=false -reconfigure -backend-config="$BUILD/backend.hcl"
"${TF[@]}" plan -input=false -var-file="$BUILD/terraform.tfvars.json" -out="$BUILD/main.tfplan"

if [[ -n "${PLAN_ONLY:-}" ]]; then
  log "plan only, nothing applied"
  exit 0
fi
if [[ -z "${AUTO_APPROVE:-}" ]]; then
  read -r -p "Apply this plan? (yes/no) " answer
  [[ "$answer" == "yes" ]] || die "aborted"
fi
"${TF[@]}" apply -input=false "$BUILD/main.tfplan"
"${TF[@]}" output

# In GitHub Actions, put the addresses people need at the top of the run's page,
# so nobody has to read the log to find the crew room.
if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  out() { "${TF[@]}" output -raw "$1" 2>/dev/null || true; }
  crew="$(out crew_url)"
  console="$(out agent_space_console_url)"
  alarm="$(out smoke_test_alarm_name)"
  {
    echo "## Deployed"
    echo
    if [[ -n "$crew" ]]; then echo "- **Crew room:** $crew (send this address to the people in CREW_ADMIN_EMAILS)"; fi
    if [[ -n "$console" ]]; then echo "- **Agent Space in the AWS console:** $console"; fi
    if [[ -n "$alarm" ]]; then echo "- **Test alarm:** $alarm (make smoke-test sets it off once)"; fi
  } >> "$GITHUB_STEP_SUMMARY"
fi

crew_address="$("${TF[@]}" output -raw crew_url 2>/dev/null || true)"
if [[ -n "$crew_address" ]]; then
  "$ROOT/scripts/check_live.sh" "$crew_address"
fi
