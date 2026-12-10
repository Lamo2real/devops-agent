#!/usr/bin/env bash
# Remove the main stack (Agent Space, roles, Lambdas, alarms).
# The bootstrap stack (state bucket, OIDC roles) is left in place.
source "$(dirname "$0")/lib.sh"
need terraform
"${CONFIG[@]}" validate
check_aws_account

if [[ "$(cfg GITHUB_MODE)" == "token" ]]; then
  # Any value passes validation; destroy does not send it anywhere.
  export TF_VAR_github_token="${DEVOPS_AGENT_GITHUB_TOKEN:-placeholder_for_destroy}"
fi
[[ -d "$BUILD/lambda" ]] || "$ROOT/scripts/build_lambda.sh"
mkdir -p "$BUILD"
"${CONFIG[@]}" backend --out "$BUILD/backend.hcl"
"${CONFIG[@]}" tfvars --offline --out "$BUILD/terraform.tfvars.json"

TF=(terraform -chdir="$ROOT/terraform/main")
"${TF[@]}" init -input=false -reconfigure -backend-config="$BUILD/backend.hcl"
warn "this permanently deletes the Agent Space $(cfg NAME_PREFIX) and its investigations"

# Agents recruited in the crew room are Agent Spaces the app created, not
# Terraform. They use the roles Terraform is about to delete, so remove them
# first (tag devops-agent-crew=<prefix>).
PREFIX="$(cfg NAME_PREFIX)"
REGION="$(cfg AWS_REGION)"
ACCOUNT="$(cfg AWS_ACCOUNT_ID)"
CREW_SPACES=()
for id in $(aws devops-agent list-agent-spaces --region "$REGION" --query 'agentSpaces[].agentSpaceId' --output text 2>/dev/null); do
  tag=$(aws devops-agent list-tags-for-resource --region "$REGION" \
    --resource-arn "arn:aws:aidevops:$REGION:$ACCOUNT:agentspace/$id" \
    --query "tags.\"devops-agent-crew\"" --output text 2>/dev/null || true)
  [[ "$tag" == "$PREFIX" ]] && CREW_SPACES+=("$id")
done
if (( ${#CREW_SPACES[@]} )); then
  warn "the crew room created ${#CREW_SPACES[@]} agent(s): ${CREW_SPACES[*]}; they are deleted too"
  if [[ -z "${AUTO_APPROVE:-}" ]]; then
    read -r -p "Delete them and continue? [y/N] " answer
    [[ "$answer" == "y" || "$answer" == "Y" ]] || die "cancelled"
  fi
  for id in "${CREW_SPACES[@]}"; do
    aws devops-agent delete-agent-space --region "$REGION" --agent-space-id "$id" >/dev/null
    log "deleted crew agent space $id"
  done
fi

"${TF[@]}" destroy -input=false -var-file="$BUILD/terraform.tfvars.json" ${AUTO_APPROVE:+-auto-approve}
