"""The crew table, for everything about cases (cases.py says what is stored in it).

Three calls: get, query and transact. The Lambdas' permissions boundary has no ConditionCheck
and no BatchGetItem, so every write is one TransactWriteItems made of puts, updates and
deletes, each with its own conditions. All of a transaction is written, or nothing.

An op is one of:

    {"put": {pk, sk, ...},     "if": [...]}
    {"update": (pk, sk), "set": {...}, "add": {...}, "remove": [...], "if": [...]}
    {"delete": (pk, sk),       "if": [...]}

A condition is (attribute, test[, value]); all of them must hold. Tests:

    exists  missing  =  <  <=  >  >=  in    as they read; false when the attribute is missing
    =?  <?  <=?                             the same, and also true when it is missing
    has  lacks                              membership in a set (lacks is true when it is missing)

"add" adds to a number or to a string set, and starts from nothing. Two ops on one item in one
transaction are refused by DynamoDB.
"""

from __future__ import annotations

import math
import os
import random
import time
import uuid
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.config import Config
from botocore.exceptions import ClientError

COMPARE = {"=", "<", "<=", ">", ">="}
# Reasons that say nothing about our conditions: another write was busy, or AWS was.
BUSY = {"TransactionConflict", "ThrottlingError", "ProvisionedThroughputExceeded"}
TRIES = 6

Op = dict[str, Any]


def clean(value: Any) -> Any:
    """What DynamoDB can store: numbers as Decimal, no empty sets."""
    if isinstance(value, bool) or value is None or isinstance(value, (str, Decimal, bytes)):
        return value
    if isinstance(value, float):
        return Decimal(str(value)) if math.isfinite(value) else str(value)
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items() if not (isinstance(v, (set, frozenset)) and not v)}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, frozenset):
        return set(value)
    return value


def plain(value: Any) -> Any:
    """What our code works with: int and float, and sets as they are."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


class _Names:
    """Placeholders for one expression: attribute names such as "state" are reserved words."""

    def __init__(self) -> None:
        self.names: dict[str, str] = {}
        self.values: dict[str, Any] = {}

    def name(self, attribute: str) -> str:
        return self.names.setdefault(attribute, f"#n{len(self.names)}")

    def value(self, value: Any) -> str:
        key = f":v{len(self.values)}"
        self.values[key] = TypeSerializer().serialize(clean(value))
        return key

    def condition(self, conditions: list[tuple[Any, ...]] | tuple[tuple[Any, ...], ...]) -> str:
        return " AND ".join(self._one(*c) for c in conditions)

    def _one(self, attribute: str, test: str, value: Any = None) -> str:
        name = self.name(attribute)
        if test == "exists":
            return f"attribute_exists({name})"
        if test == "missing":
            return f"attribute_not_exists({name})"
        if test == "in":
            return f"{name} IN ({', '.join(self.value(v) for v in value)})"
        if test in ("has", "lacks"):
            return ("" if test == "has" else "NOT ") + f"contains({name}, {self.value(value)})"
        if test.endswith("?") and test[:-1] in COMPARE:
            return f"(attribute_not_exists({name}) OR {name} {test[:-1]} {self.value(value)})"
        if test in COMPARE:
            return f"{name} {test} {self.value(value)}"
        raise ValueError(f"unknown test {test!r}")

    def fields(self, condition: str) -> dict[str, Any]:
        return {**({"ConditionExpression": condition} if condition else {}),
                **({"ExpressionAttributeNames": {v: k for k, v in self.names.items()}} if self.names else {}),
                **({"ExpressionAttributeValues": self.values} if self.values else {})}


def _wire(item: dict[str, Any]) -> dict[str, Any]:
    return {k: TypeSerializer().serialize(v) for k, v in clean(item).items()}


def _unwire(item: dict[str, Any]) -> dict[str, Any]:
    return {k: plain(TypeDeserializer().deserialize(v)) for k, v in item.items()}


def _key(pk: str, sk: str) -> dict[str, Any]:
    return {"pk": {"S": pk}, "sk": {"S": sk}}


class Table:
    def __init__(self, name: str = "", client: Any = None):
        self.name = name or os.environ.get("CREW_TABLE_NAME") or os.environ["TABLE_NAME"]
        self.client = client or boto3.client("dynamodb", config=Config(
            retries={"mode": "standard", "max_attempts": 5}, connect_timeout=5, read_timeout=10))

    def get(self, pk: str, sk: str) -> dict[str, Any] | None:
        item = self.client.get_item(TableName=self.name, Key=_key(pk, sk), ConsistentRead=True).get("Item")
        return _unwire(item) if item else None

    def query(self, pk: str, prefix: str = "", start: str = "", newest_first: bool = False, limit: int = 0,
              where: list[tuple[Any, ...]] | tuple[tuple[Any, ...], ...] = ()) -> list[dict[str, Any]]:
        """Items of one partition by sort key. start: go on after this sort key, in the direction read.
        where: conditions as above. limit counts the items that match them (0 = all)."""
        names = _Names()
        expression = f"{names.name('pk')} = {names.value(pk)}"
        if prefix:
            expression += f" AND begins_with({names.name('sk')}, {names.value(prefix)})"
        found = names.condition(where)
        kwargs: dict[str, Any] = {
            "TableName": self.name, "KeyConditionExpression": expression, "ConsistentRead": True,
            "ScanIndexForward": not newest_first, **({"FilterExpression": found} if found else {}), **names.fields("")}
        if limit and not found:
            kwargs["Limit"] = limit
        if start:
            kwargs["ExclusiveStartKey"] = _key(pk, start)
        items: list[dict[str, Any]] = []
        while True:
            page = self.client.query(**kwargs)
            items += [_unwire(i) for i in page.get("Items", [])]
            if limit and len(items) >= limit:
                return items[:limit]
            if not page.get("LastEvaluatedKey"):
                return items
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def transact(self, ops: list[Op]) -> bool:
        """True: all of it is written. False: a condition did not hold, nothing is written.
        Anything else (also when AWS stays busy) is raised: then it is not known to be written,
        and the caller's next try finds out from its own conditions."""
        items = [self._item(op) for op in ops]
        for attempt in range(1, TRIES + 1):
            try:
                # The token makes the SDK's own retry of a lost answer safe.
                self.client.transact_write_items(TransactItems=items, ClientRequestToken=str(uuid.uuid4()))
                return True
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "TransactionCanceledException":
                    raise
                reasons = {r.get("Code") for r in exc.response.get("CancellationReasons") or []} - {"None", None}
                if "ConditionalCheckFailed" in reasons:
                    return False
                if not reasons or not reasons <= BUSY or attempt == TRIES:
                    raise
            time.sleep(random.uniform(0.02, 0.05) * 2 ** attempt)
        raise AssertionError("not reached")

    def _item(self, op: Op) -> dict[str, Any]:
        names = _Names()
        if "put" in op:
            return {"Put": {"TableName": self.name, "Item": _wire(op["put"]),
                            **names.fields(names.condition(op.get("if", ())))}}
        if "delete" in op:
            return {"Delete": {"TableName": self.name, "Key": _key(*op["delete"]),
                               **names.fields(names.condition(op.get("if", ())))}}
        parts = []
        if op.get("set"):
            parts.append("SET " + ", ".join(f"{names.name(k)} = {names.value(v)}" for k, v in op["set"].items()))
        if op.get("add"):
            parts.append("ADD " + ", ".join(f"{names.name(k)} {names.value(v)}" for k, v in op["add"].items()))
        if op.get("remove"):
            parts.append("REMOVE " + ", ".join(names.name(k) for k in op["remove"]))
        return {"Update": {"TableName": self.name, "Key": _key(*op["update"]), "UpdateExpression": " ".join(parts),
                           **names.fields(names.condition(op.get("if", ())))}}


_TABLE: list[Any] = []


def db() -> Any:
    """The table, opened once per container."""
    if not _TABLE:
        _TABLE.append(Table())
    return _TABLE[0]


def use(table: Any) -> None:
    """Tests and crew-dev put a MemoryDb here; None opens the real table again."""
    _TABLE[:] = [table] if table is not None else []
