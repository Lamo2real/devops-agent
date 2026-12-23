"""The crew table in memory, with the semantics of devops_agent_lambdas.table.Table.

    db = MemoryDb()
    cases.use(db)                    # and cases.use(None) afterwards; the `db` fixture below does both

    db.items[(pk, sk)]               what is stored, to look at or to prepare
    db.before_write.append(fn)       fn() runs right before the next transact is checked: another Lambda
                                     that gets in between the read and the write. Each runs once.
    db.crash_after = n               the n-th transact from now is written and then raises Crash, as a
                                     Lambda that dies before it hears back. 0: it dies before writing.
    db.read                          items DynamoDB would have looked at so far (and charged for), also those
                                     a filter left out: what must not grow with 90 days of history
    db.on_call                       a function called at the start of every get, query and transact

Use the fixture with `from memory_db import db  # noqa: F401`.
"""

import copy
import threading

import pytest

from devops_agent_lambdas import table
from devops_agent_lambdas.table import clean, plain


class Crash(BaseException):
    """The Lambda died here. Not an Exception, so no `except Exception` can hide it."""


_ORDER = {"=": lambda a, b: a == b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
          ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}


def _kind(value):
    """DynamoDB compares only values of one type."""
    return "bool" if isinstance(value, bool) else "number" if isinstance(value, (int, float)) else type(value).__name__


def holds(item, attribute, test, *value):
    there = attribute in item
    have = item.get(attribute)
    want = plain(clean(value[0])) if value else None
    if test == "exists":
        return there
    if test == "missing":
        return not there
    if test == "in":
        return there and any(_kind(have) == _kind(w) and have == w for w in want)
    if test == "has":
        return there and isinstance(have, (set, list, str)) and want in have
    if test == "lacks":
        return not (there and isinstance(have, (set, list, str)) and want in have)
    if test.endswith("?") and not there:
        return True
    test = test.removesuffix("?")
    return there and _kind(have) == _kind(want) and _ORDER[test](have, want)


def _no_empty_set(value):
    if isinstance(value, set) and not value:
        raise ValueError("DynamoDB stores no empty set")
    return value


class MemoryDb:
    def __init__(self):
        self.items = {}
        self.before_write = []
        self.crash_after = None
        self.writes = 0
        self.read = 0
        self.on_call = lambda: None
        self._lock = threading.RLock()

    # the three calls of Table

    def get(self, pk, sk):
        self.on_call()
        with self._lock:
            self.read += 1
            item = self.items.get((pk, sk))
            return copy.deepcopy(item) if item else None

    def query(self, pk, prefix="", start="", newest_first=False, limit=0, where=()):
        self.on_call()
        with self._lock:
            found = sorted((v for (p, s), v in self.items.items() if p == pk and s.startswith(prefix)),
                           key=lambda i: i["sk"].encode(), reverse=newest_first)
            if start:
                found = [i for i in found if (i["sk"] < start if newest_first else i["sk"] > start)]
            if limit and not where:
                found = found[:limit]
            self.read += len(found)
            found = [copy.deepcopy(i) for i in found if all(holds(i, *c) for c in where)]
            return found[:limit] if limit else found

    def transact(self, ops):
        self.on_call()
        if self.before_write:
            self.before_write.pop(0)()
        with self._lock:
            if self.crash_after == 0:
                self.crash_after = None
                raise Crash
            if not 1 <= len(ops) <= 100:
                raise ValueError("a transaction has 1 to 100 ops")
            keys = [self._key(op) for op in ops]
            if len(set(keys)) != len(keys):
                raise ValueError("two ops on one item in one transaction")
            if not all(holds(self.items.get(k, {}), *c) for k, op in zip(keys, ops) for c in op.get("if", ())):
                return False
            for item in [self._after(k, op) for k, op in zip(keys, ops)]:
                key, value = item
                if value is None:
                    self.items.pop(key, None)
                else:
                    self.items[key] = value
            self.writes += 1
            if self.crash_after is not None:
                self.crash_after -= 1
                if self.crash_after == 0:
                    self.crash_after = None
                    raise Crash
            return True

    @staticmethod
    def _key(op):
        kinds = {"put", "update", "delete"} & set(op)
        if len(kinds) != 1 or set(op) - {"put", "update", "delete", "set", "add", "remove", "if"}:
            raise ValueError(f"not an op: {sorted(op)}")
        key = (op["put"]["pk"], op["put"]["sk"]) if "put" in op else tuple(op.get("update") or op["delete"])
        if len(key) != 2 or not all(isinstance(k, str) and k for k in key):
            raise ValueError(f"not a key: {key}")
        return key

    def _after(self, key, op):
        if "delete" in op:
            return key, None
        if "put" in op:
            return key, plain(clean(copy.deepcopy(op["put"])))
        item = copy.deepcopy(self.items.get(key)) or {"pk": key[0], "sk": key[1]}
        for name, value in (op.get("set") or {}).items():
            item[name] = plain(clean(copy.deepcopy(_no_empty_set(value))))
        for name, value in (op.get("add") or {}).items():
            _no_empty_set(value)
            item[name] = (item.get(name) or set()) | value if isinstance(value, set) else item.get(name, 0) + value
        for name in op.get("remove") or ():
            item.pop(name, None)
        return key, item

    # for tests

    def all(self, pk):
        return self.query(pk)

    def jobs(self, kind=""):
        return [j for j in self.all("JOB") if not kind or j["kind"] == kind]


@pytest.fixture
def db(monkeypatch):
    memory = MemoryDb()
    table.use(memory)
    for name in ("DESK_FUNCTION_NAME", "SERVICENOW_MODE", "ALERT_EMAILS_SET"):
        monkeypatch.delenv(name, raising=False)
    yield memory
    table.use(None)
