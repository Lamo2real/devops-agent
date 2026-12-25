"""What a chosen model can look at: a fixed list of tools, all read only.

The model names a tool and gives its input. This file checks both, makes the AWS call itself with the
reader role, and hands back text. The model can run no command, open no address and change nothing,
whatever a log line, a ticket or a file says. READS lists every AWS call that is possible here.

Every result has its secrets removed, is cut to 12 KB and stands between <data> and </data>, so the
model can tell what it read from what it was told. Errors are one plain sentence of ours, never the
text AWS sent.
"""

from __future__ import annotations

import copy
import json
import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, ParamValidationError

from . import notify, projects

LOG = logging.getLogger(__name__)

RESULT_BYTES = 12288
CUT = "\n[cut: the rest is left out]"
PART_BYTES = RESULT_BYTES - 500  # of a file; the rest is for the tags and the line about the next part
OPEN, CLOSE = "<data>\n", "\n</data>"
READ_MOST = 60_000  # characters looked at for secrets; far more than fits in a result

LOG_QUERIES = 5
LOG_HOURS = 24
LOG_BYTES = 10_000_000_000  # for all searches of one answer
LOG_POLL_SECONDS = 1.5
LOG_MINUTES = 60
LOG_ROWS = 100
LOG_QUERY_SECONDS = 120  # one search must not use up the time for the answer
METRIC_DAYS = 14
METRIC_POINTS = 120
CHANGE_DAYS = 90  # as long as CloudTrail keeps them
CHANGE_PAGES = 3
PROJECT_PAGES = 3

REMOVED = notify.REMOVED

# Every AWS call this file can make. _call refuses all others.
READS: dict[str, frozenset[str]] = {
    "cloudwatch": frozenset({"describe_alarms", "describe_alarm_history", "get_metric_data", "list_metrics"}),
    "logs": frozenset({"describe_log_groups", "start_query", "get_query_results", "stop_query"}),
    "cloudtrail": frozenset({"lookup_events"}),
    "lambda": frozenset({"get_function_configuration"}),
    "ecs": frozenset({"describe_services", "describe_task_definition"}),
    "ec2": frozenset({"describe_instances", "describe_volumes"}),
    "rds": frozenset({"describe_db_instances", "describe_db_clusters"}),
    "elbv2": frozenset({"describe_load_balancers", "describe_target_groups", "describe_target_health"}),
    "autoscaling": frozenset({"describe_auto_scaling_groups"}),
    "elasticache": frozenset({"describe_cache_clusters"}),
    "sqs": frozenset({"get_queue_url", "get_queue_attributes"}),
    "dynamodb": frozenset({"describe_table"}),
    "resourcegroupstaggingapi": frozenset({"get_resources"}),
}

_TEXT = {"type": "string"}
_TIME = {"type": "string", "description": "ISO 8601 time in UTC"}
CHAT, ASK = "chat", "ask"


def _schema(required: tuple[str, ...] = (), **properties: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(required), "properties": properties}


# name: (what it is for, who gets it, its input)
_SPECS: dict[str, tuple[str, tuple[str, ...], dict[str, Any]]] = {
    "alarm": ("CloudWatch alarms: one by its name, or all that are in ALARM now.", (CHAT,), _schema(name=_TEXT)),
    "metrics": ("Values of one CloudWatch metric.", (CHAT,), _schema(
        ("namespace", "metric"), namespace=_TEXT, metric=_TEXT,
        dimensions={"type": "array", "items": _schema(("name", "value"), name=_TEXT, value=_TEXT)},
        stat={"type": "string", "enum": ["Average", "Sum", "Minimum", "Maximum", "SampleCount", "p50", "p90", "p99"]},
        start=_TIME, end=_TIME)),
    "logs": ("Finds log groups by the beginning of their name (find), or searches them with CloudWatch Logs Insights "
             "(groups and query).", (CHAT,), _schema(
                 find=_TEXT, groups={"type": "array", "items": _TEXT, "maxItems": 5}, query=_TEXT, start=_TIME, end=_TIME)),
    "changes": ("Who changed what in AWS (CloudTrail), newest first.", (CHAT,), _schema(
        resource=_TEXT, event=_TEXT, start=_TIME, end=_TIME)),
    "resource": ("The settings of one AWS resource as they are now, without values that can be secret.", (CHAT, ASK), _schema(
        ("kind", "id"),
        kind={"type": "string", "enum": [
            "lambda", "ecs-service", "ecs-task-definition", "server", "disk", "database", "database-cluster", "load-balancer",
            "target-group", "scaling-group", "cache", "queue", "table", "project"]},
        id={"type": "string", "description": "Its name, id or ARN. For ecs-service: cluster/service. For project: the name of the project"})),
    "code_list": ("The files of the agent's project under one folder.", (CHAT, ASK), _schema(under=_TEXT)),
    "code_read": ("One file of the agent's project. A long file comes in parts: from_line starts further down.", (CHAT, ASK),
                  _schema(("path",), path=_TEXT, from_line={"type": "integer", "minimum": 1})),
    "playbook": ("The full text of one of the agent's playbooks.", (CHAT,), _schema(("name",), name=_TEXT)),
}
_CODE_TOOLS = ("code_list", "code_read")
_DOING = {
    "alarm": "Looking at the alarms", "metrics": "Looking at the metrics", "logs": "Searching the logs",
    "changes": "Looking at recent changes", "resource": "Looking at AWS settings", "code_list": "Reading the code",
    "code_read": "Reading the code", "playbook": "Reading a playbook",
}

_CODE_SAYS = {
    "no-project": "The agent has no project.", "no-key": "The GitHub key has not been set up yet.",
    "not-found": "There is no such file.", "not-allowed": "This file is not shown, because it can hold secrets.",
    "link": "This is a link to another file.", "too-large": "The file is too large.", "not-text": "This is not a text file.",
    "busy": "GitHub did not answer.", "refused": "GitHub does not let us read this project.",
}


@dataclass
class Context:
    """What the tools of one answer may use, and what they have used so far."""
    kind: str                                               # chat or ask
    agent: dict[str, Any]
    now_ms: int
    commit: str = ""                                        # set by the first look at the code, so all files fit together
    aws: Callable[[str], Any] | None = None                 # a boto3 client by service name, with the reader role
    code: Callable[[dict[str, Any]], dict[str, Any]] | None = None  # the code reader; None: no code can be read
    playbooks: dict[str, dict[str, Any]] = field(default_factory=dict)
    queries: int = 0
    log_bytes: int = 0
    stop_at: float = math.inf                               # time.monotonic() at which the work must stop


@dataclass
class Result:
    ok: bool
    text: str


class _Say(Exception):
    """The tool cannot answer; the text is one plain sentence for the model."""


def specs(kind: str, code: bool) -> list[dict[str, Any]]:
    """The tools for Converse. kind: chat or ask. code: whether the code can be read here."""
    return [{"toolSpec": {"name": name, "description": about, "inputSchema": {"json": copy.deepcopy(schema)}}}
            for name, (about, kinds, schema) in _SPECS.items() if kind in kinds and (code or name not in _CODE_TOOLS)]


def doing(name: str) -> str:
    return _DOING.get(name, "") if isinstance(name, str) else ""


def run(name: str, given: dict[str, Any], ctx: Context) -> Result:
    """One tool call. It never raises: a wrong name, a wrong input and an AWS error are answers too."""
    try:
        if not isinstance(name, str) or name not in _RUN or ctx.kind not in _SPECS[name][1]:
            raise _Say("There is no such tool.")
        if name in _CODE_TOOLS and ctx.code is None:
            raise _Say("The code cannot be read here.")
        if time.monotonic() >= ctx.stop_at:
            raise _Say("There is no time left for this.")
        return Result(True, _wrap(_RUN[name](_checked(given, _SPECS[name][2]), ctx)))
    except _Say as exc:
        return Result(False, _wrap(str(exc)))
    except ParamValidationError:
        return Result(False, _wrap("AWS does not accept this input. Check the names and values."))
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        LOG.warning("Tool %s: AWS answered %s", name, code)
        return Result(False, _wrap(_aws_says(code)))
    except BotoCoreError as exc:
        LOG.warning("Tool %s: %s", name, type(exc).__name__)
        return Result(False, _wrap("AWS did not answer."))
    except Exception as exc:  # one odd answer must not end the whole conversation. Only its type: the text can hold data
        LOG.error("Tool %s failed: %s", name, type(exc).__name__)
        return Result(False, _wrap("This did not work."))


def _aws_says(code: str) -> str:
    if re.search(r"AccessDenied|Unauthorized|NotAuthorized|Forbidden|OptInRequired", code):
        return "AWS does not allow the agent to read this."
    if re.search(r"Throttl|TooManyRequests|RequestLimit|LimitExceeded|SlowDown", code):
        return "AWS is busy. Try again later or ask for less."
    if re.search(r"NotFound|NonExistent|NoSuch|DoesNotExist", code):
        return "AWS does not know this name. Check it."
    if re.search(r"Malformed|Invalid|Validation|ClientException", code):
        return "AWS does not accept this input. Check the names and values."
    return "AWS did not answer."


# --- the input ----------------------------------------------------------------------------

def _checked(given: Any, schema: dict[str, Any]) -> dict[str, Any]:
    """The input, when it fits the schema. Models also send null and '' for what they leave out."""
    if given is None:
        given = {}
    if not isinstance(given, dict):
        raise _Say("The input must be an object.")
    known = schema["properties"]
    if set(given) - set(known):
        raise _Say(f"The input has a field this tool does not know. It knows: {', '.join(known)}.")
    given = {k: v for k, v in given.items() if v is not None and v != "" and v != []}
    for key in schema["required"]:
        if key not in given:
            raise _Say(f"The input needs {key}.")
    for key, value in given.items():
        _check_value(key, value, known[key])
    return given


def _check_value(key: str, value: Any, rule: dict[str, Any]) -> None:
    if rule["type"] == "array":
        if not isinstance(value, list) or len(value) > rule.get("maxItems", 30):
            raise _Say(f"{key} must be a list of at most {rule.get('maxItems', 30)}.")
        for item in value:
            if rule["items"]["type"] == "object":
                _checked(item, rule["items"])
            else:
                _check_value(key, item, rule["items"])
        return
    if rule["type"] == "integer":
        if isinstance(value, bool) or not isinstance(value, int) or value < rule["minimum"]:
            raise _Say(f"{key} must be a whole number of at least {rule['minimum']}.")
        return
    if not isinstance(value, str) or len(value) > (10_000 if key == "query" else 2048):
        raise _Say(f"{key} must be a text, and not a very long one.")
    if "enum" in rule and value not in rule["enum"]:
        raise _Say(f"{key} must be one of: {', '.join(rule['enum'])}.")


def _moment(key: str, text: str) -> datetime:
    try:
        moment = datetime.fromisoformat(text.strip())
        return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise _Say(f"{key} must be a time like 2026-01-31T08:00:00Z.") from None


def _window(given: dict[str, Any], ctx: Context, default: timedelta, most: timedelta, most_text: str) -> tuple[datetime, datetime]:
    """From when to when. Without times: the last while. With one of them, the other follows from it."""
    now = datetime.fromtimestamp(ctx.now_ms / 1000, timezone.utc)
    start = _moment("start", given["start"]) if "start" in given else None
    try:
        if "end" in given:
            end = min(_moment("end", given["end"]), now)
        else:
            end = min(start + most, now) if start else now
        start = start or end - default
    except OverflowError:
        raise _Say("These times are too far away.") from None
    if start >= end:
        raise _Say("start must be before end, and not in the future.")
    if end - start > most:
        raise _Say(f"Ask for at most {most_text} at a time.")
    return start, end


# --- the output ---------------------------------------------------------------------------

_TAG = re.compile(r"<(?=\s*/?\s*data\b)", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _wrap(text: str) -> str:
    """Without secrets, cut, and between the tags. A text that holds such a tag cannot close ours."""
    was_cut = len(text) > READ_MOST
    text = _TAG.sub("&lt;", _CONTROL.sub("", notify.redact(text[:READ_MOST])))
    raw = text.encode("utf-8", "replace")
    room = RESULT_BYTES - len(OPEN) - len(CLOSE)
    if was_cut or len(raw) > room:
        raw = raw[:room - len(CUT)]
        return OPEN + raw.decode("utf-8", "ignore") + CUT + CLOSE
    return OPEN + raw.decode("utf-8") + CLOSE


_ENVIRONMENT = {"environment", "environmentvariables", "dockerlabels", "secrets", "secretoptions"}
_NEVER = {"userdata", "repositorycredentials"}
_COMMANDS = {"command", "entrypoint"}


def _clean(value: Any, key: str = "") -> Any:
    """An AWS answer without values that can be secret, and without empty fields."""
    low = key.lower()
    if low in _NEVER:
        return REMOVED
    if low in _ENVIRONMENT:
        return _names_only(value)
    if low in _COMMANDS and isinstance(value, list):  # as one line, so '--password', 'x' is seen as one
        value = " ".join(str(v) for v in value)
    if isinstance(value, dict):
        cleaned = {str(k): _clean(v, str(k)) for k, v in value.items() if k != "ResponseMetadata"}
        return {k: v for k, v in cleaned.items() if v not in (None, "", [], {})}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, datetime):
        return _iso(value)
    if isinstance(value, str):
        return notify.redact(value)
    return value if value is None or isinstance(value, (bool, int, float)) else REMOVED


def _names_only(value: Any, in_list: bool = False) -> Any:
    """[{name, value}] and {NAME: value}: the names stay, every value goes."""
    if isinstance(value, dict):
        return {k: v if in_list and k.lower() == "name" and isinstance(v, str) else _names_only(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_names_only(v, True) for v in value]
    return REMOVED


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=lambda _: REMOVED)


def _lines(rows: list[Any]) -> str:
    return "\n".join(_json(row) for row in rows)


def _iso(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pick(item: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: item[k] for k in keys if k in item}


# --- the tools ----------------------------------------------------------------------------

def _call(ctx: Context, service: str, method: str, **given: Any) -> dict[str, Any]:
    if method not in READS.get(service, ()):
        raise _Say("This is not possible here.")
    if ctx.aws is None:
        raise _Say("AWS cannot be read here.")
    return getattr(ctx.aws(service), method)(**given)


_ALARM_KINDS = ("MetricAlarms", "CompositeAlarms", "LogAlarms")
_ALARM_TYPES = ["MetricAlarm", "CompositeAlarm", "LogAlarm"]  # without them AWS leaves some alarms out


def _alarm(given: dict[str, Any], ctx: Context) -> str:
    name = given.get("name", "")
    which = {"AlarmNames": [name.split(":alarm:")[-1]]} if name else {"StateValue": "ALARM", "MaxRecords": 100}
    answer = _call(ctx, "cloudwatch", "describe_alarms", AlarmTypes=_ALARM_TYPES, **which)
    alarms = [a for kind in _ALARM_KINDS for a in answer.get(kind) or []]
    if not name:
        if not alarms:
            return "No alarm is in ALARM now in the main AWS account, in this Region."
        rows = [_clean(_pick(a, "AlarmName", "StateReason", "StateUpdatedTimestamp", "Namespace", "MetricName", "Dimensions")) for a in alarms]
        return _lines(rows) + ("\nThere are more alarms than these." if answer.get("NextToken") else "")
    if not alarms:
        raise _Say("There is no alarm with this name.")
    history = _call(ctx, "cloudwatch", "describe_alarm_history", AlarmName=alarms[0]["AlarmName"], AlarmTypes=_ALARM_TYPES,
                    HistoryItemType="StateUpdate", MaxRecords=10, ScanBy="TimestampDescending").get("AlarmHistoryItems") or []
    return _lines([_clean(alarms[0]), *(_clean(_pick(h, "Timestamp", "HistorySummary")) for h in history)])


def _metrics(given: dict[str, Any], ctx: Context) -> str:
    start, end = _window(given, ctx, timedelta(hours=3), timedelta(days=METRIC_DAYS), f"{METRIC_DAYS} days")
    age = ctx.now_ms / 1000 - start.timestamp()
    step = 60 if age < 15 * 86400 else 300 if age < 63 * 86400 else 3600  # what CloudWatch still keeps
    period = max(1, math.ceil((end - start).total_seconds() / METRIC_POINTS / step)) * step
    stat = given.get("stat", "Average")
    dimensions = [{"Name": d["name"], "Value": d["value"]} for d in given.get("dimensions", [])]
    metric = {"Namespace": given["namespace"], "MetricName": given["metric"], "Dimensions": dimensions}
    answer = _call(ctx, "cloudwatch", "get_metric_data", StartTime=start, EndTime=end, ScanBy="TimestampAscending",
                   MetricDataQueries=[{"Id": "m1", "MetricStat": {"Metric": metric, "Period": period, "Stat": stat}}])
    found = (answer.get("MetricDataResults") or [{}])[0]
    if found.get("StatusCode") == "Forbidden":
        raise _Say("AWS does not allow the agent to read this.")
    if found.get("StatusCode") == "InternalError":
        raise _Say("AWS did not answer.")
    head = f"{stat} per {period} seconds, from {_iso(start)} to {_iso(end)}"
    points = list(zip(found.get("Timestamps") or [], found.get("Values") or []))
    if points:
        return head + "\n" + "\n".join(f"{_iso(at)} {value:.6g}" for at, value in points)
    known = _call(ctx, "cloudwatch", "list_metrics", Namespace=given["namespace"], MetricName=given["metric"]).get("Metrics") or []
    if not known:
        return f"{head}\nNo values. CloudWatch has no metric with this namespace and name from the last two weeks."
    return f"{head}\nNo values. This metric exists with these dimensions:\n" + _lines([_clean(m.get("Dimensions") or []) for m in known[:20]])


def _logs(given: dict[str, Any], ctx: Context) -> str:
    if "find" in given:
        if "groups" in given or "query" in given:
            raise _Say("Use find alone, or groups and query together.")
        answer = _call(ctx, "logs", "describe_log_groups", logGroupNamePrefix=given["find"], limit=50)
        groups = [_clean(_pick(g, "logGroupName", "storedBytes", "retentionInDays")) for g in answer.get("logGroups") or []]
        return (_lines(groups) + ("\nThere are more groups than these." if answer.get("nextToken") else "")) if groups \
            else "No log group begins like this."
    if "groups" not in given or "query" not in given:
        raise _Say("Use find alone, or groups and query together.")
    start, end = _window(given, ctx, timedelta(minutes=LOG_MINUTES), timedelta(hours=LOG_HOURS), f"{LOG_HOURS} hours")
    if ctx.queries >= LOG_QUERIES:
        raise _Say(f"The logs were searched {LOG_QUERIES} times, and that is the most for one answer.")
    if ctx.log_bytes >= LOG_BYTES:
        raise _Say("The most log data for one answer has been searched.")
    query = _call(ctx, "logs", "start_query", logGroupNames=given["groups"], queryString=given["query"], limit=LOG_ROWS,
                  startTime=int(start.timestamp()), endTime=int(end.timestamp()))["queryId"]
    ctx.queries += 1
    answer, stopped = _wait_for(query, ctx)
    rows = [{f["field"]: f.get("value", "") for f in row if f.get("field") and f["field"] != "@ptr"} for row in answer.get("results") or []]
    head = f"From {_iso(start)} to {_iso(end)}, {int((answer.get('statistics') or {}).get('bytesScanned') or 0)} bytes searched."
    return "\n".join(x for x in (head, stopped, _lines([_clean(r) for r in rows]) or "No lines found.") if x)


def _wait_for(query: str, ctx: Context) -> tuple[dict[str, Any], str]:
    """The answer of a search, and why it was stopped early ('' when it was not). It counts the bytes, and
    no search goes on without us: whatever happens here, one that is not finished is stopped."""
    until = min(ctx.stop_at, time.monotonic() + LOG_QUERY_SECONDS)
    scanned, running = 0, True
    try:
        while True:
            answer = _call(ctx, "logs", "get_query_results", queryId=query)
            scanned = max(scanned, int((answer.get("statistics") or {}).get("bytesScanned") or 0))
            status = answer.get("status")
            running = status in ("Scheduled", "Running", "Unknown")
            if status == "Complete":
                return answer, ""
            if not running:
                raise _Say("The search did not finish. Try a shorter time or a simpler query.")
            if ctx.log_bytes + scanned >= LOG_BYTES:
                return answer, "Stopped early: the most log data for one answer has been searched. These lines are not all."
            if time.monotonic() + LOG_POLL_SECONDS >= until:
                return answer, "Stopped early: the search took too long. These lines are not all."
            time.sleep(LOG_POLL_SECONDS)
    finally:
        ctx.log_bytes += scanned
        if running:
            try:
                _call(ctx, "logs", "stop_query", queryId=query)
            except (ClientError, BotoCoreError) as exc:
                LOG.warning("A log search could not be stopped: %s", type(exc).__name__)


# In a request, only numbers and texts under such names are shown. All other texts can be anything.
_PLAIN_KEY = re.compile(r"(?:name|id|identifier|arn|type|class|image|imageuri|runtime|handler|version|engine|status|state|mode"
                        r"|cluster|service|family|taskdefinition|protocol|cidrip|zone)s?$", re.IGNORECASE)


def _request(value: Any, key: str = "") -> Any:
    if key.lower() in _ENVIRONMENT | _NEVER:
        return _names_only(value)
    if isinstance(value, dict):
        return {k: _request(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_request(v, key) for v in value[:20]]
    if isinstance(value, str):
        return notify.clip(notify.redact(value), 200) if _PLAIN_KEY.search(key) else "[not shown]"
    return value


def _changes(given: dict[str, Any], ctx: Context) -> str:
    start, end = _window(given, ctx, timedelta(hours=24), timedelta(days=CHANGE_DAYS), f"{CHANGE_DAYS} days")
    resource, event = given.get("resource", ""), given.get("event", "")
    # AWS takes one condition only; the others are looked at here.
    key, value = ("ResourceName", resource) if resource else ("EventName", event) if event else ("ReadOnly", "false")
    rows: list[Any] = []
    token, more = "", False
    for _ in range(CHANGE_PAGES):
        answer = _call(ctx, "cloudtrail", "lookup_events", LookupAttributes=[{"AttributeKey": key, "AttributeValue": value}],
                       StartTime=start, EndTime=end, MaxResults=50, **({"NextToken": token} if token else {}))
        rows += [_change(e) for e in answer.get("Events") or []
                 if (e.get("EventName") == event if event else e.get("ReadOnly") != "true")]
        token = answer.get("NextToken") or ""
        more = bool(token)
        if not more or len(rows) >= 50 or time.monotonic() >= ctx.stop_at:
            break
    head = f"From {_iso(start)} to {_iso(end)}, newest first."
    return "\n".join(x for x in (head, _lines(rows) or "No changes found.", "Not all events were looked at." if more else "") if x)


def _change(event: dict[str, Any]) -> dict[str, Any]:
    try:
        full = json.loads(event.get("CloudTrailEvent") or "{}")
    except ValueError:
        full = {}
    full = full if isinstance(full, dict) else {}
    return _clean({
        "time": event.get("EventTime"), "event": event.get("EventName"), "service": event.get("EventSource"),
        "by": event.get("Username"), "error": full.get("errorCode"),
        "resources": [r.get("ResourceName") for r in event.get("Resources") or []][:10],
        "request": _json(_request(full.get("requestParameters") or {})) if full.get("requestParameters") else "",
    })


# --- resource -----------------------------------------------------------------------------

def _tail(name: str) -> str:
    """The name at the end of an ARN or an address. Queue addresses must never be used as given: the
    call would go to them."""
    return re.split(r"[:/]", name)[-1] if name.startswith(("arn:", "https:", "http:")) else name


def _first(items: list[Any] | None) -> Any:
    return items[0] if items else None


def _ecs_service(name: str, ctx: Context) -> Any:
    cluster, _, service = name.split(":service/")[-1].rpartition("/")
    found = _first(_call(ctx, "ecs", "describe_services", services=[service], **({"cluster": cluster} if cluster else {})).get("services"))
    return {**found, "events": (found.get("events") or [])[:10]} if found else None


def _server(name: str, ctx: Context) -> Any:
    name = _tail(name)
    which = {"InstanceIds": [name]} if re.fullmatch(r"i-[0-9a-f]+", name) else {"Filters": [{"Name": "tag:Name", "Values": [name]}]}
    return [i for r in _call(ctx, "ec2", "describe_instances", **which).get("Reservations") or [] for i in r.get("Instances") or []][:5]


def _by_arn_or_name(name: str, arns: str) -> dict[str, list[str]]:
    return {arns: [name]} if name.startswith("arn:") else {"Names": [name]}


def _target_group(name: str, ctx: Context) -> Any:
    group = _first(_call(ctx, "elbv2", "describe_target_groups", **_by_arn_or_name(name, "TargetGroupArns")).get("TargetGroups"))
    return group and {**group, "Targets": _call(ctx, "elbv2", "describe_target_health",
                                                TargetGroupArn=group["TargetGroupArn"]).get("TargetHealthDescriptions")}


def _queue(name: str, ctx: Context) -> Any:
    url = _call(ctx, "sqs", "get_queue_url", QueueName=_tail(name))["QueueUrl"]
    return _call(ctx, "sqs", "get_queue_attributes", QueueUrl=url, AttributeNames=["All"]).get("Attributes")


def _project(name: str, ctx: Context) -> Any:
    arns: list[str] = []
    token = ""
    for _ in range(PROJECT_PAGES):
        answer = _call(ctx, "resourcegroupstaggingapi", "get_resources", TagFilters=[{"Key": projects.tag_key(), "Values": [name]}],
                       ResourcesPerPage=100, **({"PaginationToken": token} if token else {}))
        arns += [r["ResourceARN"] for r in answer.get("ResourceTagMappingList") or []]
        token = answer.get("PaginationToken") or ""
        if not token:
            break
    return arns


_RESOURCES: dict[str, Callable[[str, Context], Any]] = {
    "lambda": lambda n, c: _call(c, "lambda", "get_function_configuration", FunctionName=n),
    "ecs-service": _ecs_service,
    "ecs-task-definition": lambda n, c: _call(c, "ecs", "describe_task_definition", taskDefinition=n).get("taskDefinition"),
    "server": _server,
    "disk": lambda n, c: _first(_call(c, "ec2", "describe_volumes", VolumeIds=[_tail(n)]).get("Volumes")),
    "database": lambda n, c: _first(_call(c, "rds", "describe_db_instances", DBInstanceIdentifier=_tail(n)).get("DBInstances")),
    "database-cluster": lambda n, c: _first(_call(c, "rds", "describe_db_clusters", DBClusterIdentifier=_tail(n)).get("DBClusters")),
    "load-balancer": lambda n, c: _first(_call(c, "elbv2", "describe_load_balancers", **_by_arn_or_name(n, "LoadBalancerArns")).get("LoadBalancers")),
    "target-group": _target_group,
    "scaling-group": lambda n, c: _first(_call(c, "autoscaling", "describe_auto_scaling_groups",
                                               AutoScalingGroupNames=[n.split("autoScalingGroupName/")[-1]]).get("AutoScalingGroups")),
    "cache": lambda n, c: _first(_call(c, "elasticache", "describe_cache_clusters", CacheClusterId=_tail(n),
                                       ShowCacheNodeInfo=True).get("CacheClusters")),
    "queue": _queue,
    "table": lambda n, c: _call(c, "dynamodb", "describe_table", TableName=_tail(n)).get("Table"),
    "project": _project,
}


def _resource(given: dict[str, Any], ctx: Context) -> str:
    found = _RESOURCES[given["kind"]](given["id"].strip(), ctx)
    if not found:
        raise _Say("AWS does not know this name. Check it.")
    return _lines([_clean(x) for x in found]) if isinstance(found, list) else _json(_clean(found))


# --- code and playbooks -------------------------------------------------------------------

def _ask_code(ctx: Context, what: str, **given: str) -> dict[str, Any]:
    answer = ctx.code({what: {"agent_id": str(ctx.agent.get("id") or ""), "commit": ctx.commit, **given}})  # type: ignore[misc]
    if not isinstance(answer, dict) or not answer.get("ok"):
        raise _Say(_CODE_SAYS.get(str((answer or {}).get("code", "")), "The code could not be read.")
                   if isinstance(answer, dict) else "The code could not be read.")
    ctx.commit = ctx.commit or str(answer.get("commit") or "")
    return answer


def _code_list(given: dict[str, Any], ctx: Context) -> str:
    answer = _ask_code(ctx, "list", under=given.get("under", ""))
    return ("\n".join(answer.get("paths") or []) or "There are no files here.") + (CUT if answer.get("cut") else "")


def _size(line: str) -> int:
    """The bytes of a line in a result, with the longer form _wrap gives a data tag."""
    return len(line.encode("utf-8", "replace")) + 1 + 3 * line.count("<")


def _code_read(given: dict[str, Any], ctx: Context) -> str:
    answer = _ask_code(ctx, "read", path=given["path"])
    lines, first = str(answer.get("text") or "").splitlines(), given.get("from_line", 1)
    if first > max(1, len(lines)):
        raise _Say(f"The file has {len(lines)} lines.")
    size, last = 0, first - 1
    while last < len(lines) and (last < first or size + _size(lines[last]) <= PART_BYTES):
        size += _size(lines[last])
        last += 1
    more = f"\n[cut: the file goes on, read it with from_line {last + 1}]" if last < len(lines) else CUT if answer.get("cut") else ""
    return "\n".join(lines[first - 1:last]) + more


def _playbook(given: dict[str, Any], ctx: Context) -> str:
    book = ctx.playbooks.get(given["name"])
    if not book:
        raise _Say("There is no such playbook.")
    return str(book.get("content") or "")


_RUN: dict[str, Callable[[dict[str, Any], Context], str]] = {
    "alarm": _alarm, "metrics": _metrics, "logs": _logs, "changes": _changes, "resource": _resource,
    "code_list": _code_list, "code_read": _code_read, "playbook": _playbook,
}


# --- the reader role ----------------------------------------------------------------------

_CONFIG = Config(connect_timeout=5, read_timeout=15, retries={"mode": "standard", "max_attempts": 3})
SESSION_SECONDS = 3600  # the most AWS allows when one role takes another
RENEW_BEFORE = timedelta(minutes=16)  # longer than the Lambda can run, so no answer outlives its session


def reader(role_arn: str) -> Callable[[str], Any]:
    """Gives boto3 clients with the read-only role, made once. The session is made at the first call
    and renewed before it ends."""
    clients: dict[str, Any] = {}
    session: dict[str, Any] = {}

    def aws(service: str) -> Any:
        if service not in READS:
            raise _Say("This is not possible here.")
        if not session or session["Expiration"] - datetime.now(timezone.utc) < RENEW_BEFORE:
            fresh = boto3.client("sts", config=_CONFIG).assume_role(
                RoleArn=role_arn, RoleSessionName="model", DurationSeconds=SESSION_SECONDS)["Credentials"]
            clients.clear()
            session.update(fresh)
        if service not in clients:
            clients[service] = boto3.client(service, config=_CONFIG, aws_access_key_id=session["AccessKeyId"],
                                            aws_secret_access_key=session["SecretAccessKey"], aws_session_token=session["SessionToken"])
        return clients[service]

    return aws
