"""What named models may use in one day, for all agents together.

    pk = COUNT   sk = <YYYY-MM-DD>#model-tokens   used: counted tokens of the day; chat: the part chat used

Counted tokens follow the price: new input and cache writes count once, cached input one tenth, output five
times. Every call is booked before it is sent, with the most it can cost, and corrected afterwards. So calls
that run at the same moment cannot go over the limit together, and a crash leaves too much booked, never too
little. Chat can use at most half of the day; the rest is kept for fixes.
"""

from __future__ import annotations

import json
import math
import os
import time
from typing import Any

from .table import db

PER_DAY = 5_000_000
KEEP_SECONDS = 7 * 86_400
UNITS = {"LogBytes": "Bytes"}


def counted(usage: dict[str, Any]) -> int:
    fresh = int(usage.get("inputTokens") or 0) + int(usage.get("cacheWriteInputTokens") or 0)
    cached = int(usage.get("cacheReadInputTokens") or 0)
    return fresh + 5 * int(usage.get("outputTokens") or 0) + -(-cached // 10)


def per_day() -> int:
    return int(os.environ.get("MODEL_TOKENS_PER_DAY") or PER_DAY)


def tokens_in(value: Any) -> int:
    """About how many tokens a part of a request is, rather too many than too few."""
    return math.ceil(len(json.dumps(value, ensure_ascii=False, default=str)) / 3)


def estimate(request: dict[str, Any]) -> int:
    """The most one call can count."""
    # A character estimate undercounts code and multilingual text. Reserve the serialized
    # UTF-8 bytes, then correct the counter using the usage returned by Bedrock.
    size = len(json.dumps(request, ensure_ascii=False, default=str).encode("utf-8"))
    return size + 5 * int(request["inferenceConfig"]["maxTokens"])


def _key(day: str) -> tuple[str, str]:
    return "COUNT", f"{day}#model-tokens"


def _day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def book(kind: str, tokens: int, now: float | None = None) -> str:
    """The day it was booked on, or "" when the limit is reached. A check is always booked."""
    now = time.time() if now is None else now
    most, conditions = per_day(), []
    if kind != "check":
        # A missing row passes <=?, so a call that is larger than the whole limit stops here.
        if tokens > (most // 2 if kind == "chat" else most):
            return ""
        conditions.append(("used", "<=?", most - tokens))
        if kind == "chat":
            conditions.append(("chat", "<=?", most // 2 - tokens))
    day = _day(now)
    booked = db().transact([{
        "update": _key(day), "set": {"expires_at": int(now) + KEEP_SECONDS},
        "add": {"used": tokens, **({"chat": tokens} if kind == "chat" else {})}, "if": conditions}])
    return day if booked else ""


def settle(kind: str, day: str, booked: int, real: int) -> None:
    """Replaces a booking with the real count, on the day of the booking."""
    more = real - booked
    if day and more:
        db().transact([{"update": _key(day), "add": {"used": more, **({"chat": more} if kind == "chat" else {})}}])


def left(now: float | None = None) -> dict[str, int]:
    row = db().get(*_key(_day(time.time() if now is None else now))) or {}
    free = max(0, per_day() - int(row.get("used") or 0))
    return {"all": free, "chat": min(free, max(0, per_day() // 2 - int(row.get("chat") or 0)))}


def metric(**values: int) -> None:
    """CloudWatch reads these from the log line (embedded metric format)."""
    if values:
        print(json.dumps({
            "_aws": {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [{
                "Namespace": "DevOpsAgent/Models", "Dimensions": [["Deployment"]],
                "Metrics": [{"Name": name, "Unit": UNITS.get(name, "Count")} for name in values]}]},
            "Deployment": os.environ.get("NAME_PREFIX", ""), **values}), flush=True)
