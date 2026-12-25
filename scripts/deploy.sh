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
if ! head="$(aws s3api head-bucket --bucket "$bucket" 2>&1)"; then
  [[ "$head" != *"(404)"* ]] || die "state bucket $bucket not found. Run: make bootstrap"
  die "cannot check the state bucket $bucket: $head"
fi

TF=(terraform -chdir="$ROOT/terraform/main")
# A pull request's plan only reads, so it takes no lock: it would make a deploy that
# starts meanwhile fail. A deploy waits for another one to finish.
LOCK=(-lock-timeout=10m)
if [[ -n "${PLAN_ONLY:-}" && -n "${CI:-}" ]]; then LOCK=(-lock=false); fi
"${TF[@]}" init -input=false -reconfigure -backend-config="$BUILD/backend.hcl"

# Turning the crew room off deletes its board, and with it the only way to manage the
# agents it made. They would stay behind and keep costing money.
if [[ "$(cfg CREW_ENABLED)" != "true" ]]; then
  resources="$("${TF[@]}" state pull)" || die "cannot read the Terraform state"
  if [[ "$resources" == *'"type": "aws_dynamodb_table",'* ]]; then
    source "$ROOT/scripts/crew_agents.sh"
    find_crew_spaces || die "cannot list Agent Spaces, so it is unknown whether the crew room still has agents"
    if (( ${#UNREAD[@]} )); then
      die "cannot tell whether these Agent Spaces are crew room agents: ${UNREAD[*]}"
    fi
    if (( ${#CREW_SPACES[@]} )); then
      die "CREW_ENABLED is off, but the crew room still has ${#CREW_SPACES[@]} agent(s). Set it to true, deploy, remove the agents in the crew room, then turn it off."
    fi
    # The app made these secrets, not Terraform, so they stay behind. Said in the plan, while the crew room is still there.
    warn "Turning the crew room off deletes its board, all cases and their history."
    warn "Sign-ins saved in the crew room (ServiceNow, Jira, Teams, GitHub webhook) can stay in Secrets Manager as $(cfg NAME_PREFIX)-crew-*. Disconnect ServiceNow, Jira and Teams in the crew room before you merge this, or have an AWS administrator delete those secrets afterwards."
    warn "Slack channels chosen in the crew room can stay behind too: SNS topics and Amazon Q channel configurations named $(cfg NAME_PREFIX)-slack-*. An AWS administrator can delete them."
    # Only warnings: a pull request's plan role may not read the crew room's table.
    left=()
    if tools="$(aws devops-agent list-services --region "$REGION" --filter-service-type mcpserver --query 'services[].serviceId' --output text)"; then
      for id in $tools; do
        [[ "$id" == "None" ]] && continue
        tag="$(aws devops-agent list-tags-for-resource --region "$REGION" --resource-arn "arn:aws:aidevops:$REGION:$ACCOUNT:service/$id" \
          --query 'tags."devops-agent-crew"' --output text)" || tag="$PREFIX"  # better one too many than a key nobody hears about
        if [[ "$tag" == "$PREFIX" ]]; then left+=("$id"); fi
      done
      if (( ${#left[@]} )); then
        warn "${#left[@]} tool server(s) of the crew room stay in AWS Ops Agent with their keys: ${left[*]}. Remove them on the crew room's Setup page before you merge this."
      fi
    else
      warn "cannot list tool servers. Remove those on the crew room's Setup page before you merge this, or they stay in AWS Ops Agent with their keys."
    fi
    left=()
    if accounts="$(aws dynamodb query --region "$REGION" --table-name "$PREFIX-crew" --key-condition-expression "pk = :a" \
        --expression-attribute-values '{":a":{"S":"ACCOUNT"}}' --query "Items[].sk.S" --output text)"; then
      for id in $accounts; do
        if [[ "$id" =~ ^[0-9]{12}$ ]]; then left+=("$id"); fi
      done
      if (( ${#left[@]} )); then
        warn "${#left[@]} other AWS account(s) are still connected. Remove them on the crew room's Setup page before you merge this, and run the text it shows. Otherwise an admin has to delete the CloudFormation stack $PREFIX-crew-account in each."
      fi
    else
      warn "cannot see which other AWS accounts are connected. Remove them on the crew room's Setup page before you merge this, or delete the stack $PREFIX-crew-account in each."
    fi
  fi
fi
"${TF[@]}" plan -input=false "${LOCK[@]}" -var-file="$BUILD/terraform.tfvars.json" -out="$BUILD/main.tfplan"

if [[ -n "${PLAN_ONLY:-}" ]]; then
  log "plan only, nothing applied"
  exit 0
fi
if [[ -z "${AUTO_APPROVE:-}" ]]; then
  read -r -p "Apply this plan? (yes/no) " answer
  [[ "$answer" == "yes" ]] || die "aborted"
fi
"${TF[@]}" apply -input=false "${LOCK[@]}" "$BUILD/main.tfplan"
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
