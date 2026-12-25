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
# Empty arrays are expanded as ${a[@]+"${a[@]}"}: bash before 4.4 (macOS /bin/bash)
# treats "${a[@]}" of an empty array as unset under set -u.
source "$ROOT/scripts/crew_agents.sh"
if find_crew_spaces; then
  :
elif [[ "$(cfg CREW_ENABLED)" == "true" ]]; then
  die "cannot list Agent Spaces (update the AWS CLI or check permissions); the crew's agents would be left behind"
else
  warn "cannot list Agent Spaces; skipping the crew room check (CREW_ENABLED is off)"
fi

# Secrets the crew room made: <prefix>-crew-*, tag devops-agent-crew=<prefix>. Webhooks for
# failed GitHub Actions runs, Teams links (-teams-*) and the ServiceNow (-servicenow) and Jira (-jira) sign-ins.
CREW_SECRETS=()
if secrets=$(aws secretsmanager list-secrets --region "$REGION" --filters Key=name,Values="$PREFIX-crew-" \
    --query "SecretList[].[Name, Tags[?Key=='devops-agent-crew'].Value | [0]]" --output text); then
  while read -r name tag; do
    [[ -n "$name" && "$tag" == "$PREFIX" ]] && CREW_SECRETS+=("$name")
  done <<< "$secrets"
elif [[ "$(cfg CREW_ENABLED)" == "true" ]]; then
  die "cannot list secrets (check permissions); the crew room's secrets would be left behind"
else
  warn "cannot list secrets; skipping the crew room's secrets (CREW_ENABLED is off)"
fi

# Tool servers connected in the crew room (Setup, Other tools), tag devops-agent-crew=<prefix>.
# AWS holds their keys. One that somebody added in the AWS console has no such tag and stays.
CREW_TOOLS=()
if tools=$(aws devops-agent list-services --region "$REGION" --filter-service-type mcpserver \
    --query 'services[].serviceId' --output text); then
  for id in $tools; do
    [[ "$id" == "None" ]] && continue
    arn="arn:aws:aidevops:$REGION:$ACCOUNT:service/$id"
    if ! tag=$(aws devops-agent list-tags-for-resource --region "$REGION" --resource-arn "$arn" \
        --query 'tags."devops-agent-crew"' --output text); then
      UNREAD+=("$arn (remove it in the AWS Ops Agent console if the crew room added it)")
      continue
    fi
    if [[ "$tag" == "$PREFIX" ]]; then CREW_TOOLS+=("$id"); fi
  done
elif [[ "$(cfg CREW_ENABLED)" == "true" ]]; then
  die "cannot list tool servers (update the AWS CLI or check permissions); those of the crew room would be left behind with their keys"
else
  warn "cannot list tool servers; skipping them (CREW_ENABLED is off)"
fi

# Slack owner channels set up in the crew room are an SNS topic <prefix>-slack-<channel>
# and an Amazon Q channel configuration (tag devops-agent-crew=<prefix>), both made by
# the app. The configurations use the Slack role Terraform is about to delete.
CHATBOT_REGION="us-east-2"  # keep in step with CHATBOT_REGION in src/devops_agent_lambdas/slack.py
SLACK_CONFIGS=()
SLACK_TOPICS=()
slack_missing() {
  if [[ "$(cfg CREW_ENABLED)" == "true" ]]; then
    die "cannot list $1 (update the AWS CLI or check permissions); the crew room's Slack channels would be left behind"
  fi
  warn "cannot list $1; skipping the Slack check (CREW_ENABLED is off)"
}
if configs=$(aws chatbot describe-slack-channel-configurations --region "$CHATBOT_REGION" \
    --query "SlackChannelConfigurations[?starts_with(ConfigurationName, '$PREFIX-')].ChatConfigurationArn" --output text); then
  for arn in $configs; do
    [[ "$arn" == "None" ]] && continue
    if ! tag=$(aws chatbot list-tags-for-resource --region "$CHATBOT_REGION" --resource-arn "$arn" \
        --query "Tags[?TagKey=='devops-agent-crew'].TagValue | [0]" --output text); then
      UNREAD+=("$arn (remove it in Amazon Q Developer in chat applications)")
      continue
    fi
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

# Accounts connected in the crew room keep a stack of their own, which only an admin of that account can
# delete. Not everyone who may destroy may read the crew room's table, so this is no reason to stop.
CREW_ACCOUNTS=()
if [[ "$(cfg CREW_ENABLED)" == "true" ]]; then
  if accounts=$(aws dynamodb query --region "$REGION" --table-name "$PREFIX-crew" --key-condition-expression "pk = :a" \
      --expression-attribute-values '{":a":{"S":"ACCOUNT"}}' --query "Items[].sk.S" --output text); then
    for id in $accounts; do
      [[ "$id" =~ ^[0-9]{12}$ ]] && CREW_ACCOUNTS+=("$id")
    done
  else
    warn "cannot see which other AWS accounts are connected; if there are any, delete the stack $PREFIX-crew-account in each"
  fi
fi

"${TF[@]}" plan -destroy -input=false -var-file="$BUILD/terraform.tfvars.json" -out="$BUILD/destroy.tfplan"
warn "this permanently deletes the Agent Space $PREFIX and its investigations"
if [[ "$(cfg CREW_ENABLED)" == "true" ]]; then
  warn "the crew room goes too: all cases, their history, the chats, the settings made there and everyone's sign-in. They cannot be brought back"
fi
if (( ${#CREW_SPACES[@]} )); then
  warn "the crew room's ${#CREW_SPACES[@]} agent(s) are deleted too: ${CREW_SPACES[*]}"
fi
if (( ${#CREW_SECRETS[@]} )); then
  warn "the crew room's ${#CREW_SECRETS[@]} secret(s) are deleted too: ${CREW_SECRETS[*]}"
fi
if (( ${#CREW_TOOLS[@]} )); then
  warn "the crew room's ${#CREW_TOOLS[@]} tool server(s) are disconnected too, with their keys: ${CREW_TOOLS[*]}"
fi
if (( ${#SLACK_CONFIGS[@]} + ${#SLACK_TOPICS[@]} )); then
  warn "the crew room's Slack set-up is deleted too: ${#SLACK_CONFIGS[@]} Amazon Q channel configuration(s) and ${#SLACK_TOPICS[@]} topic(s)"
  for arn in ${SLACK_CONFIGS[@]+"${SLACK_CONFIGS[@]}"} ${SLACK_TOPICS[@]+"${SLACK_TOPICS[@]}"}; do warn "  $arn"; done
fi
if (( ${#CREW_ACCOUNTS[@]} )); then
  warn "these AWS accounts stay connected until an admin deletes the CloudFormation stack $PREFIX-crew-account there: ${CREW_ACCOUNTS[*]}"
fi
if (( ${#UNREAD[@]} )); then
  warn "these could not be checked, so they are not deleted and may be left behind:"
  for item in "${UNREAD[@]}"; do warn "  $item"; done
fi
if [[ -z "${AUTO_APPROVE:-}" ]]; then
  read -r -p "Destroy all of this? (yes/no) " answer
  [[ "$answer" == "yes" ]] || die "cancelled, nothing deleted"
fi
for id in ${CREW_SPACES[@]+"${CREW_SPACES[@]}"}; do
  aws devops-agent delete-agent-space --region "$REGION" --agent-space-id "$id" >/dev/null
  log "deleted crew agent space $id"
done
for id in ${CREW_TOOLS[@]+"${CREW_TOOLS[@]}"}; do
  aws devops-agent deregister-service --region "$REGION" --service-id "$id" >/dev/null
  log "disconnected tool server $id"
done
for name in ${CREW_SECRETS[@]+"${CREW_SECRETS[@]}"}; do
  aws secretsmanager delete-secret --region "$REGION" --secret-id "$name" --force-delete-without-recovery >/dev/null
  log "deleted crew secret $name"
done
for arn in ${SLACK_CONFIGS[@]+"${SLACK_CONFIGS[@]}"}; do
  aws chatbot delete-slack-channel-configuration --region "$CHATBOT_REGION" --chat-configuration-arn "$arn" >/dev/null
  log "deleted Amazon Q channel configuration $arn"
done
for arn in ${SLACK_TOPICS[@]+"${SLACK_TOPICS[@]}"}; do
  aws sns delete-topic --region "$REGION" --topic-arn "$arn"
  log "deleted Slack topic $arn"
done
"${TF[@]}" apply -input=false "$BUILD/destroy.tfplan"
