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

# Agents recruited in the crew room are Agent Spaces the app created, not
# Terraform. They use the roles Terraform is about to delete, so they go too
# (tag devops-agent-crew=<prefix>).
PREFIX="$(cfg NAME_PREFIX)"
REGION="$(cfg AWS_REGION)"
ACCOUNT="$(cfg AWS_ACCOUNT_ID)"
CREW_SPACES=()
if ids=$(aws devops-agent list-agent-spaces --region "$REGION" --query 'agentSpaces[].agentSpaceId' --output text); then
  for id in $ids; do
    [[ "$id" == "None" ]] && continue
    tag=$(aws devops-agent list-tags-for-resource --region "$REGION" \
      --resource-arn "arn:aws:aidevops:$REGION:$ACCOUNT:agentspace/$id" \
      --query 'tags."devops-agent-crew"' --output text 2>/dev/null || true)
    [[ "$tag" == "$PREFIX" ]] && CREW_SPACES+=("$id")
  done
elif [[ "$(cfg CREW_ENABLED)" == "true" ]]; then
  die "cannot list Agent Spaces (update the AWS CLI or check permissions); the crew's agents would be left behind"
else
  warn "cannot list Agent Spaces; skipping the crew room check (CREW_ENABLED is off)"
fi

"${TF[@]}" plan -destroy -input=false -var-file="$BUILD/terraform.tfvars.json" -out="$BUILD/destroy.tfplan"
warn "this permanently deletes the Agent Space $PREFIX and its investigations"
if (( ${#CREW_SPACES[@]} )); then
  warn "the crew room's ${#CREW_SPACES[@]} agent(s) are deleted too: ${CREW_SPACES[*]}"
fi
if [[ -z "${AUTO_APPROVE:-}" ]]; then
  read -r -p "Destroy all of this? (yes/no) " answer
  [[ "$answer" == "yes" ]] || die "cancelled, nothing deleted"
fi
for id in "${CREW_SPACES[@]}"; do
  aws devops-agent delete-agent-space --region "$REGION" --agent-space-id "$id" >/dev/null
  log "deleted crew agent space $id"
done
"${TF[@]}" apply -input=false "$BUILD/destroy.tfplan"
