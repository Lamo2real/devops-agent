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

# Slack owner channels set up in the crew room are an SNS topic <prefix>-slack-<channel>
# and an Amazon Q channel configuration (tag devops-agent-crew=<prefix>), both made by
# the app. The configurations use the Slack role Terraform is about to delete.
CHATBOT_REGION="us-east-2"  # where the Amazon Q Developer in chat applications API is served
SLACK_CONFIGS=()
SLACK_TOPICS=()
slack_missing() {
  if [[ "$(cfg CREW_ENABLED)" == "true" && -n "$(cfg SLACK_TEAM_ID)" ]]; then
    die "cannot list $1 (update the AWS CLI or check permissions); the crew room's Slack channels would be left behind"
  fi
  warn "cannot list $1; skipping the Slack check (Slack is not set up)"
}
if configs=$(aws chatbot describe-slack-channel-configurations --region "$CHATBOT_REGION" \
    --query "SlackChannelConfigurations[?starts_with(ConfigurationName, '$PREFIX-')].ChatConfigurationArn" --output text); then
  for arn in $configs; do
    [[ "$arn" == "None" ]] && continue
    tag=$(aws chatbot list-tags-for-resource --region "$CHATBOT_REGION" --resource-arn "$arn" \
      --query "Tags[?TagKey=='devops-agent-crew'].TagValue | [0]" --output text 2>/dev/null || true)
    [[ "$tag" == "$PREFIX" ]] && SLACK_CONFIGS+=("$arn")
  done
else
  slack_missing "Amazon Q Slack channel configurations"
fi
slack_topic=":${PREFIX}-slack-[CG][A-Z0-9]+$"
if topics=$(aws sns list-topics --region "$REGION" --query 'Topics[].TopicArn' --output text); then
  for arn in $topics; do
    [[ "$arn" =~ $slack_topic ]] && SLACK_TOPICS+=("$arn")
  done
else
  slack_missing "SNS topics"
fi

"${TF[@]}" plan -destroy -input=false -var-file="$BUILD/terraform.tfvars.json" -out="$BUILD/destroy.tfplan"
warn "this permanently deletes the Agent Space $PREFIX and its investigations"
if (( ${#CREW_SPACES[@]} )); then
  warn "the crew room's ${#CREW_SPACES[@]} agent(s) are deleted too: ${CREW_SPACES[*]}"
fi
if (( ${#SLACK_CONFIGS[@]} + ${#SLACK_TOPICS[@]} )); then
  warn "the crew room's Slack set-up is deleted too: ${#SLACK_CONFIGS[@]} Amazon Q channel configuration(s) and ${#SLACK_TOPICS[@]} topic(s)"
  for arn in "${SLACK_CONFIGS[@]}" "${SLACK_TOPICS[@]}"; do warn "  $arn"; done
fi
if [[ -z "${AUTO_APPROVE:-}" ]]; then
  read -r -p "Destroy all of this? (yes/no) " answer
  [[ "$answer" == "yes" ]] || die "cancelled, nothing deleted"
fi
for id in "${CREW_SPACES[@]}"; do
  aws devops-agent delete-agent-space --region "$REGION" --agent-space-id "$id" >/dev/null
  log "deleted crew agent space $id"
done
for arn in "${SLACK_CONFIGS[@]}"; do
  aws chatbot delete-slack-channel-configuration --region "$CHATBOT_REGION" --chat-configuration-arn "$arn" >/dev/null
  log "deleted Amazon Q channel configuration $arn"
done
for arn in "${SLACK_TOPICS[@]}"; do
  aws sns delete-topic --region "$REGION" --topic-arn "$arn"
  log "deleted Slack topic $arn"
done
"${TF[@]}" apply -input=false "$BUILD/destroy.tfplan"
