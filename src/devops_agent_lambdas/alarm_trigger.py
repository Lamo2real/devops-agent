"""Start an AWS DevOps Agent investigation when a symptom alarm fires.

Trigger: EventBridge rule on "CloudWatch Alarm State Change" events whose
alarm name starts with one of ALARM_NAME_PREFIXES and whose new state is ALARM.

Design notes (from the Norway lab, 30 Oct 2026):
* Flapping alarms created 7 to 12 extra incidents. We skip a new investigation
  while one for the same alarm, created within DEDUP_WINDOW_MINUTES, is open.
* EventBridge and Lambda retry on failure. The client token is derived from
  the alarm and the state change time, so a retry never creates a second task.
* If the duplicate check itself fails (for example missing permission), we
  still start the investigation: a duplicate is cheaper than a missed incident.

Crew room on (CREW_TABLE_NAME set): every alarm of the account gets here, of any kind, and
with an alarm over many tables or services each of those that goes off (a contributor).
Each one becomes a case (cases.open_alarm), or, when AWS made it for scaling, when it
watches the agent itself, or when a person said to ignore it, a line in the crew room.
That is all this Lambda does then: the desk (desk.py) finds the project, starts the
investigation with build_task() and tells people. Nothing is caught here: when the case
cannot be stored, Lambda tries again, and then the dead-letter queue and its alarm know.
Only this stack's own alarm (the smoke test) still goes the way described above.

Alarms of other accounts come from the crew room's POST /hooks/alarms, which has checked them and
adds "crewAccount". Our own names mean nothing there: every one of them becomes a case.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import alarms, cases, projects

LOG = logging.getLogger(__name__)
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# Every other status (PENDING_TRIAGE, IN_PROGRESS, WAITING, ... and any the service
# adds later) is an investigation that is still open.
CLOSED_STATUSES = {"COMPLETED", "FAILED", "TIMED_OUT", "CANCELED", "SKIPPED"}
REFERENCE_SYSTEM = "CloudWatch"
MAX_TITLE = 400
MAX_DESCRIPTION = 10000
MAX_REFERENCE_TITLE = 512

_CLIENT = None


def client():
    """DevOps Agent client, created once per container (tests replace it)."""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = boto3.client(
            "devops-agent",
            config=Config(retries={"mode": "standard", "max_attempts": 5}, connect_timeout=5, read_timeout=20),
        )
    return _CLIENT


def _settings() -> dict[str, Any]:
    return {
        "agent_space_id": os.environ["AGENT_SPACE_ID"],
        "association_id": os.environ["ASSOCIATION_ID"],
        "priority": os.environ.get("INVESTIGATION_PRIORITY", "HIGH"),
        "dedup_minutes": int(os.environ.get("DEDUP_WINDOW_MINUTES", "60")),
        "prefixes": [p for p in os.environ.get("ALARM_NAME_PREFIXES", "").split(",") if p],
        "projects": bool(os.environ.get("CREW_TABLE_NAME")),
    }


def reference_id(alarm_arn: str) -> str:
    """Stable id for an alarm, within the 128 character API limit."""
    return "cw-alarm-" + hashlib.sha256(alarm_arn.encode()).hexdigest()[:40]


def client_token(alarm_arn: str, state_timestamp: str) -> str:
    """Same alarm + same state change = same token, so retries are idempotent."""
    return hashlib.sha256(f"{alarm_arn}|{state_timestamp}".encode()).hexdigest()[:64]


def console_url(region: str, alarm_name: str) -> str:
    quoted = urllib.parse.quote(alarm_name, safe="")
    return f"https://{region}.console.aws.amazon.com/cloudwatch/home?region={region}#alarmsV2:alarm/{quoted}"


STATE_CHANGE = alarms.STATE_CHANGE
# An alarm over many series (GROUP BY, or a log alarm split by a field) changes its own state only for
# the first one that fails. Each later one sends just this event, and only this event names the series.
CONTRIBUTOR_CHANGE = alarms.CONTRIBUTOR_CHANGE


def parse_alarm_event(event: dict[str, Any]) -> dict[str, Any] | None:
    """The alarm of this event (alarms.py says what is in it), or None for events we should ignore.
    Event shapes: https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/cloudwatch-and-eventbridge.html"""
    if event.get("detail-type") not in (STATE_CHANGE, CONTRIBUTOR_CHANGE):
        LOG.info("ignoring event with detail-type %r", event.get("detail-type"))
        return None
    detail = event.get("detail") or {}
    state = detail.get("state") or {}
    if state.get("value") != "ALARM":
        LOG.info("ignoring alarm %s in state %s", detail.get("alarmName"), state.get("value"))
        return None
    name = detail.get("alarmName")
    region = event.get("region")
    account = event.get("account")
    resources = event.get("resources") or []
    if not name or not region:
        raise ValueError("alarm event without alarmName or region")
    arn = resources[0] if resources else f"arn:aws:cloudwatch:{region}:{account}:alarm:{name}"
    previous = (detail.get("previousState") or {}).get("value", "UNKNOWN")
    config = detail.get("configuration") or {}
    return {
        "name": name,
        "arn": arn,
        "region": region,
        "account": account,
        "reason": state.get("reason", ""),
        "reason_data": state.get("reasonData", ""),
        "timestamp": state.get("timestamp") or event.get("time", ""),
        "previous": previous,
        "description": config.get("description") or "",
        "metrics": config.get("metrics") or [],
        "tags": alarms.event_tags(detail),
        "holdUntil": alarms.hold_until(detail),
        "alarmRule": config.get("alarmRule") or "",
        "triggeringAlarms": _triggering(state.get("reasonData")),
        "logGroups": config.get("logGroupIdentifiers") or [],
        **({"contributor": _contributor(detail)} if event["detail-type"] == CONTRIBUTOR_CHANGE else {}),
    }


def _contributor(detail: dict[str, Any]) -> dict[str, Any]:
    raw = detail.get("alarmContributor") or {}
    return {"id": str(raw.get("id") or ""), "attributes": {str(k): str(v) for k, v in (raw.get("attributes") or {}).items()}}


def _triggering(reason_data: Any) -> list[str]:
    """ARNs of the alarms that made a composite alarm change (state.reasonData, JSON in a string)."""
    try:
        return [a["arn"] for a in json.loads(reason_data)["triggeringAlarms"]]
    except (KeyError, TypeError, ValueError):  # any other kind of alarm
        return []


def _metric_summary(metrics: list[dict[str, Any]]) -> str:
    lines = []
    for metric in metrics[:5]:
        stat = metric.get("metricStat") or {}
        m = stat.get("metric") or {}
        if m:
            dims = ", ".join(f"{k}={v}" for k, v in (m.get("dimensions") or {}).items())
            lines.append(f"- {m.get('namespace')}/{m.get('name')} ({dims}) {stat.get('stat', '')} per {stat.get('period', '?')}s")
        elif metric.get("expression"):
            lines.append(f"- expression {metric.get('id')}: {metric['expression']}")
    return "\n".join(lines) or "- (not included in the event)"


def _case_lines(alarm: dict[str, Any]) -> list[str]:
    """What a composite or a log alarm has in place of metrics, and which parts of an alarm over many went off."""
    parts = [", ".join(f"{k}={v}" for k, v in c["attributes"].items()) for c in projects.contributors(alarm) if c.get("attributes")]
    return [*(f"Part that is in ALARM: {' '.join(part.split())[:300]}" for part in parts[:10]),
            *([f"Alarm rule: {alarm['alarmRule']}"] if alarm.get("alarmRule") else []),
            *(f"Set off by: {arn}" for arn in (alarm.get("triggeringAlarms") or [])[:10]),
            *(f"Log group: {group}" for group in (alarm.get("logGroups") or [])[:10])]


def build_task(alarm: dict[str, Any], settings: dict[str, Any], project: dict[str, Any] | None = None,
               ref: str = "") -> dict[str, Any]:
    """The create_backlog_task request. ref: cases.ref_of(case), so that the task can be found from its
    case and the other way round, and so that every try of one attempt is one task."""
    url = console_url(alarm["region"], alarm["name"])
    title = f"CloudWatch alarm {alarm['name']} is in ALARM"[:MAX_TITLE]
    scope = [
        f"Project: this alarm belongs to the repository **{project['repo']}** ({project['how']}), "
        "the one repository you are responsible for. Only look at and propose changes for this "
        "repository and the AWS resources it deploys.",
        "",
    ] if project else []
    description = "\n".join(([f"Case: {ref}", ""] if ref else []) + scope + [
        f"The symptom alarm **{alarm['name']}** changed from {alarm['previous']} to ALARM at {alarm['timestamp']}.",
        "",
        f"Account: {alarm['account']}  Region: {alarm['region']}",
        f"Alarm: {alarm['arn']}",
        f"Console: {url}",
        f"Alarm description: {alarm['description'] or '(none)'}",
        f"Reason: {alarm['reason']}",
        *(_case_lines(alarm) if ref else []),
        "",
        "Metrics:",
        _metric_summary(alarm["metrics"]),
        *([settings["note"]] if settings.get("note") else []),
        "",
        "Investigate the root cause and write a mitigation plan. Correlate with recent deployments, "
        "commits and configuration changes. Say which code or configuration change in the repository "
        "would fix the cause (file, current value, new value); do not change resources yourself."
        if project and os.environ.get("CODE_FIXES_ENABLED") == "true" else
        "Investigate the root cause and write a mitigation plan. Correlate with recent deployments, "
        "commits and configuration changes. Propose code or configuration fixes as a GitHub issue; "
        "do not change resources.",
    ])[:MAX_DESCRIPTION]
    return {
        "agentSpaceId": settings["agent_space_id"],
        "taskType": "INVESTIGATION",
        "title": title,
        "description": description,
        "priority": settings["priority"],
        "reference": {
            "system": REFERENCE_SYSTEM,
            "title": f"CloudWatch alarm {alarm['name']}"[:MAX_REFERENCE_TITLE],
            "referenceId": reference_id(alarm["arn"]),
            "referenceUrl": url,
            "associationId": settings["association_id"],
        },
        "clientToken": hashlib.sha256(ref.encode()).hexdigest() if ref else client_token(alarm["arn"], alarm["timestamp"]),
    }


def is_open(agent_space_id: str, task: dict[str, Any]) -> bool:
    status = task.get("status")
    if status == "LINKED" and task.get("primaryTaskId"):  # only as open as the investigation it was joined to
        status = client().get_backlog_task(agentSpaceId=agent_space_id, taskId=task["primaryTaskId"])["task"].get("status")
    return status not in CLOSED_STATUSES


def find_open_task(agent_space_id: str, ref_id: str, window_minutes: int, now: datetime | None = None) -> dict[str, Any] | None:
    """Open investigation for the same alarm created within the window, if any."""
    now = now or datetime.now(timezone.utc)
    kwargs: dict[str, Any] = {
        "agentSpaceId": agent_space_id,
        "filter": {"createdAfter": now - timedelta(minutes=window_minutes), "taskType": ["INVESTIGATION"]},
        "limit": 100,
        "sortField": "CREATED_AT",
        "order": "DESC",
    }
    for _ in range(10):  # at most 1000 recent tasks
        page = client().list_backlog_tasks(**kwargs)
        for task in page.get("tasks", []):
            ref = task.get("reference") or {}
            if ref.get("referenceId") == ref_id and is_open(agent_space_id, task):
                return task
        token = page.get("nextToken")
        if not token:
            return None
        kwargs["nextToken"] = token
    return None


def find_task(agent_space_id: str, ref: str, since: float) -> dict[str, Any] | None:
    """The investigation that was made for this case and attempt (build_task's ref) since then, also when
    it has ended. None: there is none. Raises when AWS does not answer: that is not "none"."""
    pages = client().get_paginator("list_backlog_tasks").paginate(
        agentSpaceId=agent_space_id, sortField="CREATED_AT", order="DESC",
        filter={"createdAfter": datetime.fromtimestamp(since - 1, timezone.utc), "taskType": ["INVESTIGATION"]})
    return next((task for page in pages for task in page.get("tasks", [])
                 if (task.get("description") or "").split("\n", 1)[0] == f"Case: {ref}"
                 and alarms.epoch(task["createdAt"]) >= since), None)


def symptom(name: str, prefixes: list[str]) -> bool:
    """A name ALARM_NAME_PREFIXES lets through; the list is never empty (config and Terraform check it)."""
    return any(name.startswith(p) for p in prefixes)


def open_case(alarm: dict[str, Any], dedup_minutes: int) -> dict[str, Any]:
    """Crew room on: store the alarm. The desk does the rest."""
    code = projects.ignore_code(alarm, cases.route_of(alarm["arn"]).get("decision"))
    if code:
        cases.ignore_alarm(alarm, code)
        out = {"status": "ignored", "alarm": alarm["name"], "why": code}
    else:
        case, how = cases.open_alarm(alarm, dedup_minutes)
        out = {"status": how, "alarm": alarm["name"], "caseId": case["sk"]}
    LOG.info(json.dumps({"msg": "alarm stored", **out}))
    return out


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    settings = _settings()
    alarm = parse_alarm_event(event)
    if alarm is None:
        return {"status": "ignored"}
    if settings["projects"] and event.get("crewAccount") and not alarms.here(alarm["arn"]):
        if not cases.note_state(alarm["arn"], alarms.ALARM, alarm["timestamp"], alarm["name"]) and alarms.state(alarm["arn"]) == alarms.OK:
            LOG.info("alarm %s was OK again before we heard that it went off, ignored", alarm["name"])
            return {"status": "over", "alarm": alarm["name"]}  # its OK came first, so nothing would ever close a case
        return open_case(alarm, settings["dedup_minutes"])
    own = os.environ.get("OWN_ALARM_PREFIX", "")
    # This stack's own alarms (the smoke test) always stay with the main Agent Space.
    if settings["projects"] and not (own and alarm["name"].startswith(own)):
        return open_case(alarm, settings["dedup_minutes"])
    if "contributor" in alarm:  # without a case the alarm's own event says enough
        return {"status": "ignored"}
    if not symptom(alarm["name"], settings["prefixes"]):
        LOG.info("alarm %s does not match ALARM_NAME_PREFIXES, ignored", alarm["name"])
        return {"status": "ignored", "alarm": alarm["name"]}
    return investigate(alarm, settings)


def investigate(alarm: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """Start the investigation in the main Agent Space, unless one is open."""
    ref_id = reference_id(alarm["arn"])
    try:
        existing = find_open_task(settings["agent_space_id"], ref_id, settings["dedup_minutes"])
    except (ClientError, BotoCoreError) as exc:
        LOG.warning("duplicate check failed, starting investigation anyway: %s", exc)
        existing = None
    if existing:
        LOG.info(json.dumps({"msg": "open investigation exists", "alarm": alarm["name"], "taskId": existing["taskId"]}))
        return {"status": "duplicate", "alarm": alarm["name"], "taskId": existing["taskId"]}
    task = client().create_backlog_task(**build_task(alarm, settings))["task"]
    LOG.info(json.dumps({"msg": "investigation started", "alarm": alarm["name"], "taskId": task["taskId"], "status": task["status"]}))
    return {"status": "created", "alarm": alarm["name"], "taskId": task["taskId"]}
