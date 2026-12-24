"""Secrets the crew app makes itself, in AWS Secrets Manager.

    <prefix>-crew-webhook-<agent id>   signs the alerts sent to that agent's webhook
    <prefix>-crew-github-webhook       GitHub signs its webhook deliveries with it
    <prefix>-crew-teams-<hash>         a Teams link (teams.secret_name): one per project, one default
    <prefix>-crew-servicenow           the ServiceNow sign-in (servicenow.secret_name)
    <prefix>-crew-jira                 the Jira sign-in (jira.secret_name)

Each carries the tag devops-agent-crew=<prefix>; scripts/destroy.sh deletes them.
"""

from __future__ import annotations

import time
from typing import Any

from botocore.exceptions import ClientError

BEING_DELETED = "InvalidRequestException"  # AWS deletes in the background; until then the name answers this
GONE = ("ResourceNotFoundException", BEING_DELETED)
WAITS = (1, 2, 3, 4)  # seconds


def agent_webhook_name(prefix: str, agent_id: str) -> str:
    return f"{prefix}-crew-webhook-{agent_id}"


def github_webhook_name(prefix: str) -> str:
    return f"{prefix}-crew-github-webhook"


def save(client: Any, name: str, value: str, tags: dict[str, str]) -> None:
    """Create the secret with these tags, or give it a new value if it exists. While AWS still deletes
    an older one of this name, wait a little."""
    for wait in (*WAITS, 0):
        try:
            try:
                client.create_secret(Name=name, SecretString=value, Tags=[{"Key": k, "Value": v} for k, v in tags.items()])
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ResourceExistsException":
                    raise
                client.put_secret_value(SecretId=name, SecretString=value)
            return
        except ClientError as exc:
            if exc.response["Error"]["Code"] != BEING_DELETED or not wait:
                raise
            time.sleep(wait)


def read(client: Any, name: str) -> str | None:
    """The secret's value, or None if there is no such secret."""
    try:
        return client.get_secret_value(SecretId=name)["SecretString"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in GONE:
            raise
        return None


def forget(client: Any, name: str) -> None:
    try:
        client.delete_secret(SecretId=name, ForceDeleteWithoutRecovery=True)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in GONE:
            raise
