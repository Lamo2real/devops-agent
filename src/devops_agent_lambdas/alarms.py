"""What CloudWatch says about an alarm: its state, its tags, and when to look at it.

Alarms are read from this account in this Region only (ACCOUNT_ID, AWS_REGION). Of an alarm from another
account (accounts.py) we know only what its events told us: its state is in its ROUTE row.

An alarm is the same dict everywhere, from alarm_trigger.parse_alarm_event or every():
name, arn, region, account, timestamp, previous, reason, reason_data, description, metrics,
and, when known: tags {key: value}, holdUntil (epoch seconds, 0 = now), alarmRule,
triggeringAlarms [arn], logGroups [name or arn].
"""

from __future__ import annotations

import logging
import os
import re
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Iterable

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from .table import db

LOG = logging.getLogger(__name__)

# DescribeAlarms leaves out every type that is not asked for.
TYPES = ["CompositeAlarm", "MetricAlarm", "LogAlarm"]
LISTS = ("MetricAlarms", "CompositeAlarms", "LogAlarms")
OK, ALARM, INSUFFICIENT_DATA, MISSING, UNKNOWN = "OK", "ALARM", "INSUFFICIENT_DATA", "MISSING", "UNKNOWN"
# The two kinds of event about an alarm: of the whole alarm, and of one of the things it watches.
STATE_CHANGE, CONTRIBUTOR_CHANGE = "CloudWatch Alarm State Change", "CloudWatch Alarm Contributor State Change"
AFTER_MUTE = 3 * 60      # seconds after a mute window before we look
SUPPRESSED = 5 * 60      # seconds before we look at an alarm another alarm suppresses

_CLIENT: list[Any] = []


def client() -> Any:
    if not _CLIENT:
        _CLIENT.append(boto3.client("cloudwatch", config=Config(
            retries={"mode": "adaptive", "max_attempts": 8}, connect_timeout=5, read_timeout=10)))
    return _CLIENT[0]


def epoch(value: Any) -> float:
    """Seconds since 1970 from any time AWS or ServiceNow writes (UTC when it names no zone), 0 if it is none."""
    if isinstance(value, bool) or value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value) / 1000 if value > 1e11 else float(value)
    if isinstance(value, datetime):
        moment = value
    else:
        text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", str(value).strip().replace("Z", "+00:00"))
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            return 0.0
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()


def here(arn: str) -> bool:
    """Is it an alarm of this account and Region?"""
    return here_in(arn, os.environ.get("ACCOUNT_ID") or "")


def here_in(arn: str, account: str) -> bool:
    """Is it an alarm of that account ("" = any) in our Region?"""
    parts = arn.split(":", 6)
    return (len(parts) == 7 and parts[2] == "cloudwatch" and parts[5] == "alarm" and bool(parts[6])
            and parts[3] == (os.environ.get("AWS_REGION") or parts[3])
            and parts[4] == (account or parts[4]))


def name_of(arn: str) -> str:
    return arn.split(":", 6)[6] if arn.count(":") >= 6 else ""


def console_url(arn: str) -> str:
    """The alarm in the AWS console."""
    region = (arn.split(":", 4) + [""] * 4)[3]
    return (f"https://{region}.console.aws.amazon.com/cloudwatch/home?region={region}#alarmsV2:alarm/"
            + urllib.parse.quote(name_of(arn), safe=""))


def state(arn: str) -> str:
    """OK, ALARM, INSUFFICIENT_DATA, MISSING (deleted), or UNKNOWN (not ours to read, or AWS did
    not answer). Never raises: UNKNOWN is never a reason to say something is fixed."""
    if not here(arn):
        return _told(arn)
    try:
        page = client().describe_alarms(AlarmNames=[name_of(arn)], AlarmTypes=TYPES)
    except (ClientError, BotoCoreError):
        LOG.warning("could not read the state of an alarm", exc_info=True)
        return UNKNOWN
    found = next((a for part in LISTS for a in page.get(part) or [] if a.get("AlarmArn") == arn), None)
    if not found:
        return MISSING
    value = found.get("StateValue")
    return value if value in (OK, ALARM, INSUFFICIENT_DATA) else UNKNOWN


def _told(arn: str) -> str:
    """The state the last event of an alarm of another account told us. UNKNOWN when that account is not connected
    any more: nobody tells us about it now."""
    from . import accounts  # it imports this module
    try:
        if not accounts.of(arn):
            return UNKNOWN
        value = (db().get("ROUTE", arn) or {}).get("state")
    except Exception:  # noqa: BLE001 - state() never raises
        LOG.warning("could not read the last known state of an alarm", exc_info=True)
        return UNKNOWN
    return value if value in (OK, ALARM, INSUFFICIENT_DATA) else UNKNOWN


def event_tags(detail: dict[str, Any]) -> dict[str, str]:
    """The tags an alarm event carries (detail.alarmTags), in either form AWS uses for tags."""
    raw = detail.get("alarmTags")
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    if isinstance(raw, list):
        return {str(t.get("Key", t.get("key"))): str(t.get("Value", t.get("value", "")))
                for t in raw if isinstance(t, dict) and t.get("Key", t.get("key"))}
    return {}


def tags(alarm: dict[str, Any], keys: Iterable[str]) -> dict[str, str]:
    """The alarm's tags: from the event when it has all of these keys, else asked from CloudWatch, because
    the alarm's owner can choose which tags are in the event, and AWS shortens a long list.
    An alarm that is gone has none. Any other error is raised: no answer is not "no tag"."""
    known = alarm.get("tags") or {}
    if all(k in known for k in keys):
        return known
    try:
        found = client().list_tags_for_resource(ResourceARN=alarm["arn"]).get("Tags", [])
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("ResourceNotFoundException", "ResourceNotFound"):
            return known
        raise
    return {**known, **{t["Key"]: t.get("Value", "") for t in found}}


def hold_until(detail: dict[str, Any], now: float | None = None) -> int:
    """When to look at this firing (epoch seconds), 0 = at once. A muted alarm: 3 minutes after its
    mute window. One that another alarm suppresses: in 5 minutes. Then check state() first."""
    now = now if now is not None else time.time()
    status = detail.get("state") if isinstance(detail.get("state"), dict) else {}
    ends = [epoch((part.get("muteDetail") or {}).get("muteWindowEnd")) for part in (detail, status)
            if isinstance(part.get("muteDetail"), dict)]
    end = max(ends, default=0)
    if end > now:
        return int(end) + AFTER_MUTE
    if ends or status.get("actionsSuppressedBy") or detail.get("actionsSuppressedBy"):
        return int(now) + SUPPRESSED
    return 0


def _metric(name: Any, namespace: Any, dimensions: Any, stat: Any, period: Any) -> dict[str, Any]:
    return {"metricStat": {"metric": {"name": name or "", "namespace": namespace or "", "dimensions": {
        d["Name"]: d["Value"] for d in dimensions or []}}, "stat": stat or "", "period": period or 0}}


def _from_describe(raw: dict[str, Any]) -> dict[str, Any]:
    """A DescribeAlarms alarm in the form of an alarm event."""
    parts = raw["AlarmArn"].split(":", 6)
    metrics = [_metric(raw["MetricName"], raw.get("Namespace"), raw.get("Dimensions"),
                       raw.get("Statistic") or raw.get("ExtendedStatistic"), raw.get("Period"))] if raw.get("MetricName") else []
    for query in raw.get("Metrics") or []:
        stat = query.get("MetricStat") or {}
        metric = stat.get("Metric") or {}
        account = {"accountId": query["AccountId"]} if query.get("AccountId") else {}  # another account's metric
        metrics.append({"id": query.get("Id", ""), **account, **(
            _metric(metric.get("MetricName"), metric.get("Namespace"), metric.get("Dimensions"), stat.get("Stat"), stat.get("Period"))
            if metric else {"expression": query.get("Expression") or ""})})
    since = raw.get("StateTransitionedTimestamp") or raw.get("StateUpdatedTimestamp")
    return {
        "name": raw["AlarmName"], "arn": raw["AlarmArn"], "region": parts[3], "account": parts[4],
        "timestamp": since.isoformat() if isinstance(since, datetime) else str(since or ""), "previous": "UNKNOWN",
        "reason": raw.get("StateReason") or "", "reason_data": raw.get("StateReasonData") or "",
        "description": raw.get("AlarmDescription") or "", "metrics": metrics, "alarmRule": raw.get("AlarmRule") or "",
        "logGroups": list((raw.get("ScheduledQueryConfiguration") or {}).get("LogGroupIdentifiers") or []),
        "state": raw.get("StateValue") or UNKNOWN,
    }


def every(children_of: str = "") -> list[dict[str, Any]]:
    """Every alarm of this account and Region (or the children of this composite alarm), each with
    its state as well. Raises when CloudWatch does not answer."""
    kwargs: dict[str, Any] = {"AlarmTypes": TYPES, "MaxRecords": 100, **({"ChildrenOfAlarmName": children_of} if children_of else {})}
    if children_of:
        kwargs.pop("AlarmTypes")  # AWS takes only MaxRecords and NextToken with it, and returns names and ARNs
    out: list[dict[str, Any]] = []
    while True:
        page = client().describe_alarms(**kwargs)
        out += [_from_describe(a) for part in LISTS for a in page.get(part) or []]
        if not page.get("NextToken"):
            return out
        kwargs["NextToken"] = page["NextToken"]


def read(arns: Iterable[str]) -> list[dict[str, Any]]:
    """These alarms with all we need to know about them. One that is gone is left out. One of another
    account has only its name and the state we were told, and is left out while we know no state."""
    arns = list(arns)
    names = [name_of(a) for a in arns if here(a)]
    out: list[dict[str, Any]] = []
    for arn in arns:
        if not here(arn) and (value := _told(arn)) != UNKNOWN:
            parts = arn.split(":", 6)
            out.append({"name": parts[6], "arn": arn, "region": parts[3], "account": parts[4], "timestamp": "", "previous": UNKNOWN,
                        "reason": "", "reason_data": "", "description": "", "metrics": [], "state": value})
    for i in range(0, len(names), 100):  # DescribeAlarms takes 100 names
        page = client().describe_alarms(AlarmNames=names[i:i + 100], AlarmTypes=TYPES, MaxRecords=100)
        out += [_from_describe(a) for part in LISTS for a in page.get(part) or []]
    return out


def mentioned(text: str, known: Iterable[tuple[str, str]]) -> list[str]:
    """The ARNs of the alarms (name, arn) this text names exactly, by ARN or by name. A name that
    is one plain word ("disk", "CPU") counts only as part of its ARN: people write such words anyway.
    HighCPU and DatabaseConnections are not such words."""
    def there(what: str) -> bool:
        return bool(re.search(r"(?<![\w-])" + re.escape(what) + r"(?![\w-])", text))
    return [arn for name, arn in known if there(arn) or (re.search(r"[\W\d_]|[a-z][A-Z]|[A-Z]{2}[a-z]{2}", name) and there(name))]
