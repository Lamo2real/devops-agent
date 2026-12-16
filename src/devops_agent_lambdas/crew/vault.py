"""Secrets the crew app makes itself, in AWS Secrets Manager.

    <prefix>-crew-webhook-<agent id>   signs the alerts sent to that agent's webhook
    <prefix>-crew-github-webhook       GitHub signs its webhook deliveries with it

Each carries the tag devops-agent-crew=<prefix>; scripts/destroy.sh deletes them.
"""

from __future__ import annotations

from typing import Any

from botocore.exceptions import ClientError


def agent_webhook_name(prefix: str, agent_id: str) -> str:
    return f"{prefix}-crew-webhook-{agent_id}"


def github_webhook_name(prefix: str) -> str:
    return f"{prefix}-crew-github-webhook"


def save(client: Any, name: str, value: str, tags: dict[str, str]) -> None:
    """Create the secret with these tags, or give it a new value if it exists."""
    try:
        client.create_secret(Name=name, SecretString=value, Tags=[{"Key": k, "Value": v} for k, v in tags.items()])
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceExistsException":
            raise
        client.put_secret_value(SecretId=name, SecretString=value)


def read(client: Any, name: str) -> str | None:
    """The secret's value, or None if there is no such secret."""
    try:
        return client.get_secret_value(SecretId=name)["SecretString"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
        return None


def forget(client: Any, name: str) -> None:
    try:
        client.delete_secret(SecretId=name, ForceDeleteWithoutRecovery=True)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
