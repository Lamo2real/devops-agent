"""The texts an admin pastes in AWS CloudShell to connect, link and remove an extra AWS account.

Only values that match our own patterns go into a text, so nothing in one can end a quote or start a command.
Each text runs in a bash of its own, fed by a quoted here-document: a stop then ends that bash and not the
window, and the outer shell changes nothing in it. No "!" anywhere, because an interactive bash replaces it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent / "account.yaml"
END, YAML_END = "CREW_ROOM_END", "CREW_ROOM_TEMPLATE"
MAX_ROLE_NAME = 64
SHAPES = {
    "prefix": r"[a-z][a-z0-9-]{1,40}", "region": r"[a-z]{2}(-[a-z]+)+-[0-9]", "account": r"[0-9]{12}",
    "address": r"https://[a-z0-9.-]{1,253}(:[0-9]{1,5})?/hooks/alarms", "key": r"[A-Za-z0-9_-]{43}",
    "space": r"[A-Za-z0-9-]{1,128}", "partition": r"aws(-cn|-us-gov)?",
    "role": r"arn:aws(-cn|-us-gov)?:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]{1,128}",
}


def checked(kind: str, value: str) -> str:
    if not re.fullmatch(SHAPES[kind], value or "", re.ASCII):
        raise ValueError(f"not a {kind} we can put in a text to paste")
    return value


def role_name(prefix: str) -> str:
    return f"DevOpsAgentRole-CrewAccount-{prefix}"


def role_arn(partition: str, account: str, prefix: str) -> str:
    return f"arn:{checked('partition', partition)}:iam::{checked('account', account)}:role/{role_name(checked('prefix', prefix))}"


def _script(account: str, where: str, lines: list[str]) -> str:
    """Stops with one plain line when it is pasted in another account."""
    return "\n".join([
        f"bash <<'{END}'",
        "set -euo pipefail",
        "here=$(aws sts get-caller-identity --query Account --output text)",
        f"if [ \"$here\" = '{checked('account', account)}' ]; then :; else",
        f"  echo \"Nothing was changed. This is account $here. Open {where} {account} and paste the text there.\"",
        "  exit 1",
        "fi",
        *lines, END, ""])


def connect(*, prefix: str, region: str, main: str, account: str, address: str, key: str) -> str:
    """Runs in the extra account. Safe to run again: it changes the stack that is there."""
    stack, region = f"{checked('prefix', prefix)}-crew-account", checked("region", region)
    entry = json.dumps([{"Source": "crew-room.check", "DetailType": "Crew room check", "Detail": "{}"}])
    at = f"--stack-name '{stack}' --region '{region}'"
    return _script(account, "account", [
        "file=$(mktemp)",
        "trap 'rm -f \"$file\"' EXIT",
        f"cat > \"$file\" <<'{YAML_END}'",
        TEMPLATE.read_text(encoding="utf-8").rstrip("\n"),
        YAML_END,
        f"state=$(aws cloudformation describe-stacks {at} --query 'Stacks[0].StackStatus' --output text 2>/dev/null || true)",
        "if [ \"$state\" = ROLLBACK_COMPLETE ]; then",
        "  echo 'The last try did not finish. Cleaning up first.'",
        f"  aws cloudformation delete-stack {at}",
        f"  aws cloudformation wait stack-delete-complete {at}",
        "fi",
        f"aws cloudformation deploy {at} --template-file \"$file\" --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset"
        f" --parameter-overrides 'Prefix={prefix}' 'MainAccount={checked('account', main)}'"
        f" 'CrewAddress={checked('address', address)}' 'CrewKey={checked('key', key)}'",
        "for try in 1 2 3; do",
        f"  aws events put-events --region '{region}' --entries '{entry}' --output text > /dev/null",
        "  echo \"Test signal $try of 3 sent.\"",
        "  if [ \"$try\" -lt 3 ]; then sleep 20; fi",
        "done",
        "echo 'Done. Go back to the crew room.'",
    ])


def link(*, region: str, main: str, pairs: list[tuple[str, str]]) -> str:
    """Runs in the main account: (Agent Space, role ARN) for every link that waits. '' for none."""
    if not pairs:
        return ""
    calls = []
    for space, role in pairs:
        account = checked("role", role).split(":")[4]
        config = json.dumps({"sourceAws": {"accountId": account, "accountType": "source", "assumableRoleArn": role}})
        calls.append(f"link '{checked('space', space)}' '{account}' '{config}'")
    region = checked("region", region)
    return _script(main, "your main account", [
        "failed=0",
        "link() {",
        f"  have=$(aws devops-agent list-associations --region '{region}' --agent-space-id \"$1\""
        " --query \"associations[?configuration.sourceAws.accountId=='$2'].associationId\" --output text) || { failed=1; return 0; }",
        "  if [ -n \"${have#None}\" ]; then echo \"Account $2 is linked already.\"; return 0; fi",
        f"  if aws devops-agent associate-service --region '{region}' --agent-space-id \"$1\" --service-id aws --configuration \"$3\" > /dev/null",
        "  then echo \"Account $2 is linked.\"; else failed=1; fi",
        "}",
        *calls,
        "if [ \"$failed\" = 1 ]; then echo 'Not everything was linked. The lines above say why. You can paste this text again.'; exit 1; fi",
        "echo 'Done. Go back to the crew room.'",
    ])


def remove(*, prefix: str, region: str, account: str) -> str:
    """Runs in the extra account, after the crew room has forgotten it."""
    at = f"--stack-name '{checked('prefix', prefix)}-crew-account' --region '{checked('region', region)}'"
    return _script(account, "account", [
        f"aws cloudformation delete-stack {at}",
        f"aws cloudformation wait stack-delete-complete {at}",
        "echo 'Done. The crew room can no longer look at this account.'",
    ])
