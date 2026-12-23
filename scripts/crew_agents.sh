# Finds the agents made in the crew room: Agent Spaces with the tag
# devops-agent-crew=<prefix>. Sourced by deploy.sh and destroy.sh, after lib.sh.
# shellcheck shell=bash disable=SC2034
PREFIX="$(cfg NAME_PREFIX)"
REGION="$(cfg AWS_REGION)"
ACCOUNT="$(cfg AWS_ACCOUNT_ID)"
CREW_SPACES=()
UNREAD=()  # Agent Spaces whose tags could not be read

find_crew_spaces() {
  local ids id arn tag
  ids=$(aws devops-agent list-agent-spaces --region "$REGION" --query 'agentSpaces[].agentSpaceId' --output text) || return 1
  for id in $ids; do
    [[ "$id" == "None" ]] && continue
    arn="arn:aws:aidevops:$REGION:$ACCOUNT:agentspace/$id"
    if ! tag=$(aws devops-agent list-tags-for-resource --region "$REGION" --resource-arn "$arn" \
        --query 'tags."devops-agent-crew"' --output text); then
      UNREAD+=("$arn (delete it in the AWS DevOps Agent console if it is a crew room agent)")
      continue
    fi
    if [[ "$tag" == "$PREFIX" ]]; then CREW_SPACES+=("$id"); fi
  done
}
