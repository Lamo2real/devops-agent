"""More AWS accounts: whose alarms reach the crew room, and which agent may read them.

An operator connects an account in the crew room (crew/account_routes.py). An admin of that account pastes
one text there, which makes a role that only AWS Ops Agent can use and a rule that sends the account's alarms
to POST /hooks/alarms. An admin of the main account pastes a second text, which links the agents: the crew
room may not do that itself, because AWS then asks for the right to pass every role of the main account.

    ACCOUNT  <12 digits>   {name, repo: "" = ask a person, roleArn, keyHash, nextKeys, seenAt, lastAlarmAt,
                            state, addedAt, by}. Only the SHA-256 of a key is stored. nextKeys: those of new
                            keys nobody used yet, oldest first.
    AGENT    <id>          accounts: [id] what an operator ticked; applied.accounts {id: {associationId, state,
                            problem}} what AWS answered. Ticked and not applied: an admin still has to link it.
                            applied.outsideUntil: when a link to another tool or account was last taken away.

Only alarms from the Region of the crew room come in. Their state is the last one that was sent to us
(ROUTE state, stateAt): nothing here reads CloudWatch of another account.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from . import alarms
from .table import db

LOG = logging.getLogger(__name__)

ID = re.compile(r"[0-9]{12}")
NEW, CONNECTED, REMOVING = "new", "connected", "removing"
LINKED, WAITING, FAILED = "linked", "waiting-admin", "failed"


def account_of(arn: str) -> str:
    return (arn.split(":", 5) + [""] * 5)[4]


def of(arn: str) -> dict[str, Any] | None:
    """The connected account this alarm is from, or None: it is ours, or from somewhere we do not know."""
    account = account_of(arn)
    if alarms.here(arn) or not alarms.here_in(arn, account) or not ID.fullmatch(account):
        return None
    row = db().get("ACCOUNT", account)
    return row if row and row.get("state") == CONNECTED else None


def wanted(agent: dict[str, Any]) -> list[str]:
    return [str(a) for a in agent.get("accounts") or []]


def links(agent: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return (agent.get("applied") or {}).get("accounts") or {}


def link_state(agent: dict[str, Any], account: str) -> str:
    return (links(agent).get(account) or {}).get("state") or WAITING


def outside(agent_id: str, arn: str, since: float | None = None) -> bool:
    """Can text of people we do not know steer this investigation? Yes for an alarm from another account, and
    for an agent that reads other tools or accounts, or did so after `since`, when the investigation began. A fix
    then waits for a person (cases.effective_policy). When the agent's row cannot be read the answer is yes."""
    if arn and not alarms.here(arn):
        return True
    if not agent_id:
        return False  # the main agent: Terraform manages it, and it never changes a project's code
    try:
        agent = db().get("AGENT", agent_id)
    except Exception:  # noqa: BLE001 - not knowing is no reason to merge by itself
        LOG.warning("could not read which tools an agent uses", exc_info=True)
        return True
    until = int((agent or {}).get("applied", {}).get("outsideUntil") or 0)
    return not agent or reads_outside(agent) or bool(until and since is not None and until >= since)


def uses_tools(agent: dict[str, Any]) -> bool:
    return bool(agent.get("tools") or (agent.get("applied") or {}).get("tools"))


def reads_outside(agent: dict[str, Any]) -> bool:
    """Other tools or other accounts, chosen or still linked. An account that only waits counts too: an admin
    links it in AWS, and we hear about that later."""
    return bool(uses_tools(agent) or wanted(agent) or links(agent))


def cannot_read(agent_id: str, arn: str) -> str:
    """One sentence when the agent looks at an alarm of an account it is not linked to yet, else ''."""
    account = of(arn)
    if not account or (agent_id and link_state(db().get("AGENT", agent_id) or {}, account["sk"]) == LINKED):
        return ""
    return f"The agent cannot read {account['name']} yet."
