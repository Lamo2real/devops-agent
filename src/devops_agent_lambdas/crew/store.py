"""Board storage in one DynamoDB table (pk, sk).

    pk = "REPO"            sk = repository name   imported repositories; field
                                                  "agent" = id of the one agent on it
    pk = "AGENT"           sk = agent id          agents, desired and applied state
    pk = "SKILL"           sk = playbook name     playbooks the operations team wrote
    pk = "CHAT#<agent id>" sk = "<ms>-<n>"        chat lines (expire after 30 days)
    pk = "HOOK"            sk = "github"          the GitHub Actions webhook: when its
                                                  secret was made, its last delivery

Everything about cases is in the same table and goes through cases.py and table.py.
"""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

CHAT_TTL_SECONDS = 30 * 24 * 3600


def plain(value: Any) -> Any:
    """DynamoDB numbers come back as Decimal; JSON wants int/float."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


class Store:
    def __init__(self, table: Any = None):
        self.table = table or boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])

    def list(self, pk: str, after: str | None = None, limit: int | None = None,
             since: str | None = None, newest_first: bool = False) -> list[dict[str, Any]]:
        """Items of one partition by sort key: after = strictly greater, since =
        greater or equal, newest_first = descending (with limit: the last ones)."""
        condition = Key("pk").eq(pk)
        if after:
            condition = condition & Key("sk").gt(after)
        elif since:
            condition = condition & Key("sk").gte(since)
        # Consistent like get: callers read an item, then a list, and compare them.
        kwargs: dict[str, Any] = {"KeyConditionExpression": condition, "ScanIndexForward": not newest_first,
                                  "ConsistentRead": True}
        if limit:
            kwargs["Limit"] = limit
        items: list[dict[str, Any]] = []
        while True:
            page = self.table.query(**kwargs)
            items.extend(plain(page.get("Items", [])))
            if limit and len(items) >= limit:
                return items[:limit]
            if "LastEvaluatedKey" not in page:
                return items
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def get(self, pk: str, sk: str) -> dict[str, Any] | None:
        item = self.table.get_item(Key={"pk": pk, "sk": sk}, ConsistentRead=True).get("Item")
        return plain(item) if item else None

    def put(self, pk: str, sk: str, item: dict[str, Any]) -> None:
        self.table.put_item(Item={**item, "pk": pk, "sk": sk})

    def set_fields(self, pk: str, sk: str, fields: dict[str, Any]) -> None:
        """Update only these attributes of an existing item, so concurrent
        writers (apply, chat worker) never overwrite each other's fields."""
        self._update(pk, sk, fields, ConditionExpression=Attr("pk").exists())

    def upsert(self, pk: str, sk: str, fields: dict[str, Any]) -> None:
        """Update only these attributes, creating the item if it does not exist."""
        self._update(pk, sk, fields)

    def _update(self, pk: str, sk: str, fields: dict[str, Any], **condition: Any) -> None:
        if not fields:
            return
        names = {f"#a{i}": k for i, k in enumerate(fields)}
        values = {f":v{i}": v for i, v in enumerate(fields.values())}
        self.table.update_item(
            Key={"pk": pk, "sk": sk},
            UpdateExpression="SET " + ", ".join(f"#a{i} = :v{i}" for i in range(len(fields))),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            **condition,
        )

    def delete(self, pk: str, sk: str) -> None:
        self.table.delete_item(Key={"pk": pk, "sk": sk})

    def delete_all(self, pk: str) -> None:
        with self.table.batch_writer() as batch:
            for item in self.list(pk):
                batch.delete_item(Key={"pk": pk, "sk": item["sk"]})

    def claim(self, pk: str, sk: str, flag: str, now_ms: int, stale_ms: int) -> bool:
        """Set item[flag] = now unless another request holds it (and is not stale)."""
        try:
            self.table.update_item(
                Key={"pk": pk, "sk": sk},
                UpdateExpression="SET #f = :now",
                ConditionExpression=Attr("pk").exists() & (Attr(flag).not_exists() | Attr(flag).eq(0) | Attr(flag).lt(now_ms - stale_ms)),
                ExpressionAttributeNames={"#f": flag},
                ExpressionAttributeValues={":now": now_ms},
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def release(self, pk: str, sk: str, flag: str) -> None:
        try:
            self.table.update_item(
                Key={"pk": pk, "sk": sk},
                UpdateExpression="SET #f = :zero",
                ConditionExpression=Attr("pk").exists(),
                ExpressionAttributeNames={"#f": flag},
                ExpressionAttributeValues={":zero": 0},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    def create(self, pk: str, sk: str, item: dict[str, Any]) -> bool:
        """Put the item only if it does not exist yet."""
        try:
            self.table.put_item(Item={**item, "pk": pk, "sk": sk}, ConditionExpression=Attr("pk").not_exists())
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def take(self, pk: str, sk: str, field: str, owner: str) -> bool:
        """Set item[field] = owner if the item exists and nobody else holds it.
        Atomic, so two requests can never both take the same item."""
        try:
            self.table.update_item(
                Key={"pk": pk, "sk": sk},
                UpdateExpression="SET #f = :me",
                ConditionExpression=Attr("pk").exists() & (Attr(field).not_exists() | Attr(field).eq("") | Attr(field).eq(owner)),
                ExpressionAttributeNames={"#f": field},
                ExpressionAttributeValues={":me": owner},
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def delete_unless_held(self, pk: str, sk: str, field: str) -> bool:
        """Delete the item unless someone holds item[field]. Atomic with take, so
        an item is never deleted from under a holder that just took it."""
        try:
            self.table.delete_item(
                Key={"pk": pk, "sk": sk},
                ConditionExpression=Attr(field).not_exists() | Attr(field).eq(""),
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def give_back(self, pk: str, sk: str, field: str, owner: str) -> None:
        """Clear item[field] if owner still holds it."""
        try:
            self.table.update_item(
                Key={"pk": pk, "sk": sk},
                UpdateExpression="SET #f = :none",
                ConditionExpression=Attr("pk").exists() & Attr(field).eq(owner),
                ExpressionAttributeNames={"#f": field},
                ExpressionAttributeValues={":none": ""},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
