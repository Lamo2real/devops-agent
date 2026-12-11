"""One record per alarm firing that an agent investigates, in the crew table.

  pk INCIDENT, sk <task id>   what fired, where it went, how far the fix got (state)
  pk ALARM,    sk <alarm ARN> the alarm's open fix, and when fixes were tried (loop guard)

States: INVESTIGATING -> FIXING -> PR_OPEN -> (MERGED ->) FIXED, or NEEDS_YOU / NO_FIX at any step.
Records expire after 30 days (the table's TTL attribute expires_at).
"""

from __future__ import annotations

import os
import time
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

KEEP_SECONDS = 30 * 24 * 3600
INVESTIGATING, FIXING, PR_OPEN, MERGED, FIXED, NEEDS_YOU, NO_FIX = (
    "INVESTIGATING", "FIXING", "PR_OPEN", "MERGED", "FIXED", "NEEDS_YOU", "NO_FIX")

_TABLE: list[Any] = []


def table() -> Any:
    if not _TABLE:
        _TABLE.append(boto3.resource("dynamodb").Table(os.environ["CREW_TABLE_NAME"]))
    return _TABLE[0]


def record(task_id: str, alarm: dict[str, Any], project: dict[str, Any], execution_id: str = "",
           now: float | None = None) -> None:
    now = int(now if now is not None else time.time())
    item = {
        "pk": "INCIDENT", "sk": task_id, "state": INVESTIGATING,
        "agentSpaceId": project["agent"]["agentSpaceId"], "agentId": project["agent"]["id"],
        "agentName": project["agent"]["name"], "repo": project["repo"],
        "alarmName": alarm["name"], "alarmArn": alarm["arn"], "region": alarm["region"],
        "account": alarm.get("account") or "", "since": alarm["timestamp"],
        "createdAt": now, "updatedAt": now, "expires_at": now + KEEP_SECONDS,
    }
    if execution_id:
        item["executionId"] = execution_id
    try:
        # Once: a redelivered alarm returns the same task, whose incident may be further along.
        table().put_item(Item=item, ConditionExpression="attribute_not_exists(sk)")
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def get(task_id: str) -> dict[str, Any] | None:
    return table().get_item(Key={"pk": "INCIDENT", "sk": task_id}, ConsistentRead=True).get("Item")


def claim(task_id: str, stale_before: int, now: float | None = None) -> bool:
    """INVESTIGATING -> FIXING, or take over a FIXING run that died before stale_before.
    True for exactly one caller."""
    now = int(now if now is not None else time.time())
    try:
        table().update_item(
            Key={"pk": "INCIDENT", "sk": task_id},
            UpdateExpression="SET #s = :fixing, fixingSince = :now, updatedAt = :now, "
                             "attempts = if_not_exists(attempts, :zero) + :one",
            ConditionExpression="#s = :investigating OR (#s = :fixing AND fixingSince < :stale)",
            ExpressionAttributeNames={"#s": "state"},
            ExpressionAttributeValues={":fixing": FIXING, ":investigating": INVESTIGATING,
                                       ":now": now, ":stale": stale_before, ":zero": 0, ":one": 1},
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def update(task_id: str, fields: dict[str, Any], now: float | None = None) -> None:
    fields = {**fields, "updatedAt": int(now if now is not None else time.time())}
    names = {f"#f{i}": k for i, k in enumerate(fields)}
    values = {f":v{i}": v for i, v in enumerate(fields.values())}
    table().update_item(
        Key={"pk": "INCIDENT", "sk": task_id},
        UpdateExpression="SET " + ", ".join(f"#f{i} = :v{i}" for i in range(len(fields))),
        ExpressionAttributeNames=names, ExpressionAttributeValues=values,
    )


def open_ones(state: str) -> list[dict[str, Any]]:
    items, kwargs = [], {"KeyConditionExpression": Key("pk").eq("INCIDENT"), "FilterExpression": Attr("state").eq(state)}
    while True:
        page = table().query(**kwargs)
        items.extend(page.get("Items", []))
        if not page.get("LastEvaluatedKey"):
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def alarm_state(alarm_arn: str) -> dict[str, Any]:
    return table().get_item(Key={"pk": "ALARM", "sk": alarm_arn}, ConsistentRead=True).get("Item") or {}


def set_alarm_state(alarm_arn: str, fields: dict[str, Any], now: float | None = None) -> None:
    now = int(now if now is not None else time.time())
    item = {**alarm_state(alarm_arn), **fields, "pk": "ALARM", "sk": alarm_arn, "expires_at": now + KEEP_SECONDS}
    table().put_item(Item=item)
